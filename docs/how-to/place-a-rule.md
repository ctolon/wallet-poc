# Decide where a rule belongs

"Nobody may pay more than 1000 without a second person" can be written in a prompt, in the settings, in a tool or in the service that pays. Only the last one holds, whatever happens in front of it.

```mermaid
flowchart LR
  prompt[Prompt<br/>a wish] --> settings[Settings<br/>who asks, who sees what] --> tool[Tool or plugin<br/>checks this application] --> service[(The service that acts<br/>checks everybody)]
```

| The rule | Belongs in | Because |
|---|---|---|
| Tone, language, when to ask back | The [prompt](add-a-prompt.md) | It does no harm if the model forgets it once |
| Which agent has which tool, who may use an agent | The [agent](add-an-agent.md): `tools`, `allowed_groups` | What a model does not have, it cannot use |
| What waits for the user | [`hitl`](add-an-approval-rule.md) | The harness stops the call, not the model |
| What must not be said or read | [Guards](add-a-guard.md) | They see the text on its way |
| Limits on amounts, who may see which record, working hours, a second person | **The service that does it** | It also holds for the web shop, for scripts and for a mistake here |
| How much a user may spend here | `quota`, `rate_limit` | |

Approval by the user is not a limit: users approve their own transfers. For a rule about users, the service has to know who is asking. Pass that on with [the user's own account](connect-accounts-of-users.md) or a header from `agents.forward_headers`, and never as an argument that the model fills in.

## With Open Policy Agent

When your rules are already in [OPA](https://www.openpolicyagent.org), let the service that acts ask it. The harness can ask the same rules earlier, so that the model hears "not allowed" before anybody is bothered with a failed call. That is a convenience on top, a [plugin](add-a-plugin.md):

```python
# src/wallet_assistant/agent_runtime/plugins.py
import httpx

OPA = "http://opa:8181/v1/data/agents/allow"


async def allowed(question: dict[str, Any]) -> bool:
    try:
        async with httpx.AsyncClient(timeout=2) as http:
            reply = await http.post(OPA, json={"input": question})
            return reply.raise_for_status().json().get("result") is True
    except (httpx.HTTPError, ValueError):
        return False  # no answer is a no


@plugin("company_policy")
@dataclass
class CompanyPolicy(AbstractCapability[Any]):
    """Asks Open Policy Agent before a tool runs."""

    async def wrap_tool_execute(self, ctx: Any, *, call: Any, tool_def: Any, args: Any, handler: Any) -> Any:
        run = ctx.deps.run
        if not await allowed({"tool": call.tool_name, "args": args, "user": run.user_id, "groups": list(run.groups), "agent": run.agent_id}):
            return "The company's rules do not allow this."
        return await handler(args)
```

```rego
package agents

default allow := false

allow if not startswith(input.tool, "pay_")

allow if {
    input.tool == "pay_invoice"
    input.args.amount <= 1000
    "finance" in input.groups
}
```

Switch it on in every agent that needs it, and in its subagents: `"plugins": ["company_policy"]`.

- `result` is missing when the rule does not exist, so a wrong address or package counts as no.
- A plugin runs after the approval. The user may have approved what is refused then, and sees the refusal in the answer.
- Personal data in `args` reaches OPA as it is, and its decision log keeps it. Mask it there.
- Test the rules with `opa test`; that belongs to them, not to this project.

There is no policy engine in the application itself. It could only decide about calls that come through here, and rules in two places start to differ.
