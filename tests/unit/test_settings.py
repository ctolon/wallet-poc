from __future__ import annotations

import datetime as dt
import os
import ssl
from pathlib import Path
from typing import Any

import httpx
import pytest
from jinja2.exceptions import SecurityError

from wallet_assistant.adapters import tls
from wallet_assistant.agent_runtime.instructions import Instructions
from wallet_assistant.config.settings import AgentSettings, SandboxPolicy, SandboxSettings
from wallet_assistant.domain.errors import ValidationFailed


def test_variables_in_prompts() -> None:
    today = dt.datetime.now(dt.UTC).date().isoformat()
    text = "{{ company }}, {{date}}, {{ user_id }}{% if vip %}, treat them well{% endif %}"
    values = {"company": "{{ user_id }}", "vip": True}  # a value is not a template
    assert (
        Instructions(AgentSettings(variables=values)).render(text, "ada")
        == f"{{{{ user_id }}}}, {today}, ada, treat them well"
    )
    acme = Instructions(
        AgentSettings(variables={"company": "Acme"}, snippets={"tone": "Be kind, {{ user_id }}."})
    )
    assert acme.render('{% include "tone" %}', "ada") == "Be kind, ada."
    with pytest.raises(ValidationFailed, match="unknown prompt snippets: nope"):
        acme.check('{% include "nope" %}')
    acme.check("{{ company }} {{ date }}")
    with pytest.raises(ValidationFailed, match="vip"):
        acme.check(text)
    with pytest.raises(ValidationFailed, match="not a valid template"):
        acme.check("{% if date %}")
    with pytest.raises(SecurityError):  # administrators write prompts, but may not run Python with them
        acme.render("{{ user_id.__class__.__mro__ }}", "ada")


def test_folders_of_the_sandbox() -> None:
    usual = SandboxSettings()
    assert (usual.work_dir, usual.temp_dir, usual.skills_at) == ("/workspace", "/tmp", "/tmp/skills")
    own = SandboxSettings(provider="docker", work_dir="/home/agent", temp_dir="/scratch")
    assert own.skills_at == "/scratch/skills" and own.variables == {
        "HOME": "/home/agent",
        "TMPDIR": "/scratch",
    }
    for wrong in ({"work_dir": "relative"}, {"work_dir": "/a b"}, {"work_dir": "/x", "temp_dir": "/x"}):
        with pytest.raises(ValueError, match="work_dir"):
            SandboxSettings.model_validate(wrong)
    with pytest.raises(ValueError, match="skills_dir must be in"):
        SandboxSettings(skills_dir="/opt/skills")
    assert (
        SandboxSettings(skills_dir="/opt/skills", policy=SandboxPolicy(read_only=False)).skills_at
        == "/opt/skills"
    )


def test_a_summary_keeps_one_way() -> None:
    with pytest.raises(ValueError, match="exclude each other"):
        AgentSettings(keep_tokens=1000, keep_percent=40)


def test_a_summary_prompt_needs_the_messages() -> None:
    assert AgentSettings(summary_prompt="Shorten: {messages}").summary_prompt
    for wrong in ("Shorten it", "Shorten {messages} for {who}", "Shorten {messages"):
        with pytest.raises(ValueError, match="summary_prompt"):
            AgentSettings(summary_prompt=wrong)


def test_own_certificates_are_trusted_besides_the_public_ones(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    for name in tls.VARIABLES:
        monkeypatch.setenv(name, "")
    key, now = ec.generate_private_key(ec.SECP256R1()), dt.datetime.now(dt.UTC)
    who = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "Our own authority")])
    made = x509.CertificateBuilder(who, who, key.public_key(), 1, now, now + dt.timedelta(days=1))
    ca = made.add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True).sign(
        key, hashes.SHA256()
    )
    file = tmp_path / "ca.pem"
    file.write_bytes(ca.public_bytes(serialization.Encoding.PEM))
    before = len(httpx.create_ssl_context().get_ca_certs())
    tls.trust(str(file))
    known: list[Any] = httpx.create_ssl_context().get_ca_certs()
    assert len(known) == before + 1 and "Our own authority" in str(known)
    assert os.environ["REQUESTS_CA_BUNDLE"] == os.environ["SSL_CERT_FILE"]

    file = tmp_path / "wrong.pem"
    file.write_text("not a certificate")
    with pytest.raises(ssl.SSLError):
        tls.trust(str(file))
