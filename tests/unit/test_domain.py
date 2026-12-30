import json

import pytest
from pydantic import ValidationError

from wallet_assistant.config import Settings
from wallet_assistant.domain.models import RunStatus, args_hash, can_transition
from wallet_assistant.domain.pii import PiiVault, StreamUnmasker, iban_ok, redact, tckn_ok

IBAN, TCKN, CARD = "TR330006100519786457841326", "10000000146", "4242 4242 4242 4242"


@pytest.mark.parametrize(
    ("text", "kind"),
    [
        (IBAN, "IBAN"),
        ("TR33 0006 1005 1978 6457 8413 26", "IBAN"),
        ("tr330006100519786457841326", "IBAN"),
        ("DE89370400440532013000", "IBAN"),
        (TCKN, "TCKN"),
        (CARD, "CARD"),
        ("0532 123 45 67", "PHONE"),
        ("+905321234567", "PHONE"),
        ("ayse.yilmaz@example.com.tr", "EMAIL"),
    ],
)
def test_personal_data_is_masked_and_restored(text: str, kind: str) -> None:
    vault, sentence = PiiVault(), f"Note: {text}, all right?"
    masked = vault.mask(sentence)
    assert masked == f"Note: <{kind}_1>, all right?"
    assert vault.unmask(masked) == sentence
    assert text not in redact(sentence)


@pytest.mark.parametrize(
    "text", ["12345678901", "4242 4242 4242 4241", "Amount 1250.50 TRY", "acc-1", "order 100000"]
)
def test_ordinary_numbers_are_left_alone(text: str) -> None:
    assert PiiVault().mask(text) == text


@pytest.mark.parametrize(
    "secret", [IBAN, TCKN, CARD, "0532 123 45 67", "ayse@example.com", "DE89370400440532013000"]
)
def test_personal_data_is_found_inside_json(secret: str) -> None:
    text = json.dumps({"note": f"ilk\n{secret}\nson", "nested": json.dumps(f"a\t{secret}")})
    vault = PiiVault()
    assert secret not in vault.mask(text) and secret not in redact(text)
    assert vault.unmask(vault.mask(text)) == text


def test_same_value_gets_the_same_token() -> None:
    vault = PiiVault()
    assert vault.mask(f"{IBAN} and TR33 0006 1005 1978 6457 8413 26") == "<IBAN_1> and <IBAN_1>"


def test_unknown_tokens_are_not_invented() -> None:
    assert PiiVault().unmask("<IBAN_7>") == "<IBAN_7>"


@pytest.mark.parametrize("size", range(1, 12))
def test_split_tokens_are_restored_in_a_stream(size: int) -> None:
    vault = PiiVault()
    text = vault.mask(f"a < b, {IBAN} <b>x</b> and {TCKN}")
    stream = StreamUnmasker(vault)
    out = "".join(stream.feed(text[i : i + size]) for i in range(0, len(text), size)) + stream.flush()
    assert out == vault.unmask(text)
    assert IBAN in out


def test_checksums() -> None:
    assert iban_ok(IBAN) and not iban_ok(IBAN[:-1] + "7")
    assert tckn_ok(TCKN) and not tckn_ok("10000000147")


def test_args_hash_ignores_type_and_empty_values_but_not_content() -> None:
    base = args_hash("t", {"amount": "100", "x": "a"})
    assert base == args_hash("t", {"x": "a", "amount": 100, "description": ""})
    assert base != args_hash("t", {"amount": "101", "x": "a"})
    assert base != args_hash("u", {"amount": "100", "x": "a"})


def test_finished_runs_never_change() -> None:
    for src in (s for s in RunStatus if s.terminal):
        assert not any(can_transition(src, dst) for dst in RunStatus)


SAFE = {
    "environment": "production",
    "auth": {"api_key_pepper": "p"},
    "security": {"encryption_key": "k"},
    "llm": {"models": {"default": {"provider": "vllm", "model": "m", "base_url": "http://vllm/v1"}}},
    "embedding": {"provider": "openai_compatible", "base_url": "http://vllm/v1"},
    "vector": {"backend": "pgvector"},
    "queue": {"backend": "postgres"},
}


def make(**changes: object) -> Settings:
    return Settings(_env_file=None, **{**SAFE, **changes})  # type: ignore[arg-type]


def test_safe_production_configuration_starts() -> None:
    assert make().features.hitl


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"auth": {"api_key_pepper": "p", "methods": []}}, "at least one entry"),
        ({"features": {"hitl": False}}, "without user approval"),
        ({"security": {}}, "encryption_key"),
        ({"persistence": {"agent_files": "filesystem", "encrypt_files": False}}, "encrypt_files"),
        ({"auth": {}}, "api_key_pepper"),
        ({"llm": {}}, "fake llm"),
        ({"embedding": {}}, "hash embedding"),
        ({"vector": {"backend": "memory"}}, "in-memory"),
        ({"webhooks": {"allow_private_networks": True}}, "allow_private_networks"),
        (
            {
                "features": {"pii_masking": False},
                "llm": {"models": {"default": {"provider": "openai", "model": "m"}}},
            },
            "pii_masking",
        ),
        ({"queue": {"backend": "memory"}}, "in-memory"),
        (
            {"auth": {"api_key_pepper": "p", "methods": ["jwt"], "jwt": {"public_key": "k"}}},
            "issuer and audience",
        ),
    ],
)
def test_unsafe_production_configuration_is_refused(changes: dict[str, object], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        make(**changes)


def test_unapproved_writes_need_an_explicit_override() -> None:
    assert make(features={"hitl": False}, allow_unapproved_writes=True)


@pytest.mark.parametrize(
    ("text", "hidden"),
    [
        ("kart 4111111111111111 12/27", CARD),
        ("4111 1111 1111 1111 123 cvv", "4111 1111 1111 1111"),
        ("karta 250 4111111111111111", CARD),
        ("DE89370400440532013000 send EUR", "DE89370400440532013000"),
        ("ara: 0 532 123 45 67", "532 123 45 67"),
        ("532 123 45 67 numaram", "532 123 45 67"),
        ("5321234567", "5321234567"),
        ("+90 (532) 123-45-67", "123-45-67"),
        ("4111111111111111 5555555555554444", "5555555555554444"),
    ],
)
def test_neighbouring_numbers_do_not_hide_personal_data(text: str, hidden: str) -> None:
    vault = PiiVault()
    assert hidden not in vault.mask(text) and hidden not in redact(text)
    assert vault.unmask(vault.mask(text)) == text


@pytest.mark.parametrize(
    "text",
    ["1250.50 TL", "referans 1234567890123", "2026-12-29 06:31:21", "TRF00000001", "5 adet 100 200 300"],
)
def test_ordinary_numbers_stay(text: str) -> None:
    assert redact(text) == text


def test_long_digit_runs_are_scanned_quickly() -> None:
    import time

    started = time.perf_counter()
    redact("1 " * 4000 + "4" * 4000 + "a" * 4000)
    assert time.perf_counter() - started < 2


async def test_empty_secret_file_is_refused_in_production(tmp_path: object) -> None:
    from wallet_assistant.bootstrap import build

    empty = f"{tmp_path}/key"
    open(empty, "w").close()
    with pytest.raises(ValueError, match="encryption_key is required"):
        async with build(make(security={"encryption_key": f"file:{empty}"})):
            pass


def test_model_settings_need_an_address_where_there_is_no_default() -> None:
    with pytest.raises(ValidationError, match="needs base_url"):
        make(llm={"models": {"default": {"provider": "azure_openai", "model": "gpt"}}})


@pytest.mark.parametrize(
    ("text", "left"),
    [
        ("key sk-proj-abcdefghijklmnopqrstuvwxyz123456 end", "sk-proj"),
        ("AKIAIOSFODNN7EXAMPLE", "AKIA"),
        ("-----BEGIN PRIVATE KEY-----\nMIIEvQ\n-----END PRIVATE KEY-----", "MIIEvQ"),
    ],
)
def test_secrets_are_removed_from_tool_results(text: str, left: str) -> None:
    from wallet_assistant.agent_runtime.guards import redact_secrets

    assert left not in redact_secrets(text)
    assert redact_secrets("an ordinary sentence, order 123456") == "an ordinary sentence, order 123456"
