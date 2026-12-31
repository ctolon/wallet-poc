import json
from decimal import Decimal
from pathlib import Path

import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError

import server


@pytest.fixture
def as_user(monkeypatch: pytest.MonkeyPatch):
    def become(name: str | None) -> None:
        monkeypatch.setattr(server, "get_http_headers", lambda: {server.HEADER: name} if name is not None else {})

    return become


async def call(tool: str, **args: object):
    async with Client(server.mcp) as client:
        return json.loads((await client.call_tool(tool, args)).content[0].text)


async def test_everybody_sees_their_own_wallet(as_user) -> None:
    assert len(server.USERS) == 4
    for name in server.USERS:
        as_user(name)
        assert (await call("get_profile"))["user"] == name


@pytest.mark.parametrize("name", [None, "", "emma", "emma.wilson/..", "somebody.else"])
async def test_without_a_known_user_nothing_is_said(as_user, name: str | None) -> None:
    as_user(name)
    with pytest.raises(ToolError):
        await call("get_balances")


async def test_no_tool_takes_a_user() -> None:
    async with Client(server.mcp) as client:
        tools = await client.list_tools()
    assert len(tools) == 9
    assert not [t.name for t in tools for p in t.model_dump(by_alias=True)["inputSchema"].get("properties", {}) if "user" in p]


async def test_transactions_can_be_narrowed_and_added_up(as_user) -> None:
    as_user("emma.wilson")
    food = await call("list_transactions", category="groceries", days=30)
    assert food["found"] == 3 and all(t["counterparty"] == "Fresh Market" for t in food["transactions"])
    total = await call("get_spending_summary", days=30)
    groceries = next(x for x in total["spent_by_category"] if x["category"] == "groceries")
    assert groceries["amount"] == "172.37" and total["received"] == {"EUR": "3450.00"}


async def test_a_card_is_frozen_only_for_its_owner(as_user) -> None:
    as_user("emma.wilson")
    assert (await call("freeze_card", last_four="4417"))["status"] == "frozen"
    assert (await call("get_cards"))[0]["status"] == "frozen"
    assert (await call("freeze_card", last_four="4417", frozen=False))["status"] == "active"
    as_user("liam.carter")
    with pytest.raises(ToolError):
        await call("freeze_card", last_four="4417")


async def test_a_transfer_is_checked_first(as_user) -> None:
    as_user("liam.carter")
    fine = await call("check_transfer", to="emma", amount="20")
    assert fine["possible"] and (fine["to"], fine["amount"], fine["currency"]) == ("Emma Wilson", "20.00", "EUR")
    for args, reason in (
        ({"to": "Nobody Known", "amount": "5"}, "no contact"),
        ({"to": "emma", "amount": "400"}, "not enough"),
        ({"to": "emma", "amount": "5", "currency": "USD"}, "only possible in EUR"),
    ):
        assert reason in (await call("check_transfer", **args))["reason"]
    as_user("noah.bennett")
    assert "one day" not in str(await call("check_transfer", to="emma", amount="1000"))
    assert "more than zero" in (await call("check_transfer", to="emma", amount="0.00"))["reason"]
    for amount in ("-5", "1.234", "1e3"):
        with pytest.raises(ToolError):
            await call("check_transfer", to="emma", amount=amount)


async def test_money_is_sent_once(as_user) -> None:
    as_user("emma.wilson")
    before = Decimal((await call("get_balances"))[0]["available"])
    as_user("sofia.rossi")
    mine = Decimal((await call("get_balances"))[0]["available"])
    order = {"to": "Emma Wilson", "amount": "10.50", "reference": "test-00001", "note": "Lunch"}
    first = await call("send_money", **order)
    assert first == await call("send_money", **order)
    assert Decimal((await call("get_balances"))[0]["available"]) == mine - Decimal("10.50")
    with pytest.raises(ToolError):
        await call("send_money", **{**order, "amount": "11"})
    assert await call("get_transfer", reference=order["reference"]) == first
    with pytest.raises(ToolError):
        await call("get_transfer", reference="tr-nobody-knows")
    as_user("emma.wilson")
    assert Decimal((await call("get_balances"))[0]["available"]) == before + Decimal("10.50")
    assert (await call("list_transactions", days=1, category="transfer"))["transactions"][0]["note"] == "Lunch"


def test_the_login_page_offers_the_same_users() -> None:
    shown = json.loads((Path(__file__).parents[2] / "web/src/lib/demo-users.json").read_text())
    assert {u["id"]: u["name"] for u in shown} == {k: v["profile"]["name"] for k, v in server.USERS.items()}
