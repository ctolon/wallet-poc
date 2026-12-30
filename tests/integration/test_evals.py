from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import sqlalchemy as sa

from tests.conftest import Client, postgres_only, running
from tests.integration.test_api import make_agent
from tests.integration.test_knowledge import _kb
from wallet_assistant.domain.models import Webhook
from wallet_assistant.evals.runner import evaluate, load_cases

CASES = """
- {name: good, input: Say hello world to Ada, contains: ["Ada"], no_approval: true}
- {name: proposes, input: 'Send a message to a@b.com: "hi"', approval: {tool: send_message, args: {text: hi}}}
- {name: wrong, input: hello, contains: [absent], approval: {tool: send_message}}
"""


async def test_cases_are_checked_and_reported(api: Client, make_settings: Any, tmp_path: Path) -> None:
    (tmp_path / "c.yaml").write_text(CASES)
    assert not await evaluate(make_settings(), "assistant", tmp_path / "c.yaml", tmp_path / "r.json")
    report = {r["name"]: r for r in json.loads((tmp_path / "r.json").read_text())}
    assert [report[n]["passed"] for n in ("good", "proposes", "wrong")] == [True, True, False]
    assert len(report["wrong"]["problems"]) == 2


async def test_built_in_cases_pass_with_the_scripted_model(
    api: Client, make_settings: Any, tmp_path: Path
) -> None:
    """Those without the wallet, whose server is not running here."""
    cases = [x.model_dump() for x in load_cases(None) if not x.headers]
    (tmp_path / "c.yaml").write_text(json.dumps(cases))
    assert len(cases) == 5 and await evaluate(make_settings(), "assistant", tmp_path / "c.yaml", None)


@postgres_only
async def test_eval_leaves_no_trace(api: Client, make_settings: Any) -> None:
    async with api.c.uow() as u:
        w = await u.webhooks.add(
            Webhook("https://example.invalid/x", ["run.succeeded", "run.interrupted", "run.cancelled"], "s")
        )
        await u.commit()
    await evaluate(make_settings(), "assistant", None, None)
    async with api.c.uow() as u:
        found = await u.webhook_deliveries.find(webhook_id=w.id)
        # A run of another test may end just now; one of the evaluation is not in this database.
        n = len([d for d in found if not await u.runs.get(d.payload["run_id"])])
        await u.webhooks.delete(id=w.id)
        await u.commit()
    assert n == 0, f"{n} deliveries queued"
    async with api.c.engine.connect() as c:
        left = "select count(*) from information_schema.schemata where schema_name like 'eval_%'"
        assert (await c.execute(sa.text(left))).scalar() == 0


async def test_an_evaluation_finds_the_real_documents(make_settings: Any, tmp_path: Path) -> None:
    from wallet_assistant.evals import runner

    vectors: dict[str, Any] = {
        "backend": "filesystem",
        "path": str(tmp_path / "vectors"),
    }  # the evaluation opens them itself
    settings = make_settings(vector=vectors)
    async with running(settings) as api:
        kb = await _kb(api, {"pens.txt": "A pen is three euros."})
        agent = await make_agent(api, tools=["search_knowledge"], knowledge_base_ids=[kb])
        (tmp_path / "c.yaml").write_text(
            '- {name: finds, input: \'use search_knowledge {"query": "pen euros"}\', contains: ["three euros"]}'
        )
        assert await runner.evaluate(settings, agent["slug"], tmp_path / "c.yaml", None)
