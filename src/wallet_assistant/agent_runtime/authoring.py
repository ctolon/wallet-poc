"""Code that an agent writes for this process: parts of itself, and models for its answers. See features.agent_code."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic_ai.workspaces import AuthorityWorkspace, LocalWorkspaceBackend, Workspace

from wallet_assistant.agent_runtime.config import AgentConfig
from wallet_assistant.domain.schemas import ANSWER


@dataclass
class Authoring:
    capabilities: list[Any]  # with the tools to write
    output: Any = None  # stands for the model that the agent writes
    creation: Any = None
    workspace: Any = None

    async def written(self) -> list[Any]:
        """What was written and approved earlier. It takes effect for everybody who uses the agent."""
        return await self.creation.load_active(self.workspace) if self.creation else []


def authoring(c: AgentConfig, root: str, author: dict[str, Any] | None) -> Authoring | None:
    """`author` names the agent, and says whether whoever asked may let it write."""
    if not author:
        return None
    from pydantic_ai_harness import DynamicOutput
    from pydantic_ai_harness.capability_creation import CapabilityCreation

    folder = (Path(root) / author["agent"]).absolute()
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    creation = CapabilityCreation(folder / "capabilities") if c.writes_capabilities else None
    models = DynamicOutput(folder / "answers") if c.writes_answer_formats and author["may"] else None
    for part in (creation, models):
        if part:
            part.directory.mkdir(exist_ok=True, mode=0o700)
    return Authoring(
        [x for x in (creation if author["may"] else None, models) if x],
        models.placeholder_output_type(name=ANSWER) if models else None,
        creation,
        AuthorityWorkspace(Workspace(LocalWorkspaceBackend(folder)), authority={str(folder): "operator"}),
    )
