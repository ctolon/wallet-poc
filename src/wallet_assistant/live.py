"""Changes settings and skills while the application runs.

The settings of the start are the base. On top of them come the changes made through the API, which `live_config.backend`
keeps, and prompts from MLflow. Every process looks for news every few seconds, builds the affected parts anew and swaps
them in one step: runs that are under way end with what they began with.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
from collections.abc import AsyncGenerator, Awaitable, Callable, Mapping
from pathlib import Path
from typing import Any

from pydantic import SecretStr, TypeAdapter, ValidationError

from wallet_assistant.adapters.skills.library import SkillLibrary, valid
from wallet_assistant.agent_runtime.notes import attack
from wallet_assistant.application.audit import Audit
from wallet_assistant.application.ports import LiveStore, PromptSource, UowFactory
from wallet_assistant.config.settings import LIVE_SECTIONS, Settings
from wallet_assistant.domain.errors import Conflict, NotFound, PreconditionFailed, ValidationFailed
from wallet_assistant.domain.models import LiveVersion, Principal

log = logging.getLogger(__name__)
SETTINGS = "settings"
SKILL = "skill:"
_REFERENCE = re.compile(r"(env|file|vault|aws|azure|gcp):.+")
_FIXED = {
    "rate_limit.backend",
    "knowledge.encrypt_passages",
    "agents.recall_embedded",
}  # read once, at the start
Adopt = Callable[[Settings], Awaitable[Callable[[], None]]]
"""Builds everything from settings and refuses what does not fit; calling the result puts it to use."""


def merged(old: Any, change: Any) -> Any:
    """JSON Merge Patch, RFC 7396: maps are merged, null removes, everything else replaces."""
    if not isinstance(change, Mapping):
        return change
    out = dict(old) if isinstance(old, Mapping) else {}
    for key, value in change.items():
        if value is None:
            out.pop(key, None)
        else:
            out[key] = merged(out.get(key), value)
    return out


def _check(change: Any, now: Any, path: tuple[str, ...]) -> None:
    """Pydantic ignores unknown names, and secrets do not belong into a store that people read."""
    if (name := ".".join(path)) in _FIXED:
        raise ValidationFailed(f"{name} needs a restart")
    if isinstance(now, SecretStr):
        if change and not _REFERENCE.fullmatch(str(change)):
            raise ValidationFailed(f"{name} is a secret; give a reference such as env:NAME")
    elif isinstance(change, Mapping) and isinstance(now, Mapping):
        for key, value in change.items():
            if key not in now:
                raise ValidationFailed(f"there is no setting {'.'.join((*path, key))}")
            _check(value, now[key], (*path, key))
    elif isinstance(change, list) and isinstance(now, list):
        for a, b in zip(change, now, strict=False):
            _check(a, b, path)


def _adapter(name: str) -> TypeAdapter[Any]:
    kind: Any = Settings.model_fields[name].annotation
    return TypeAdapter(kind)


def combined(base: Settings, changes: Mapping[str, Any], snippets: Mapping[str, str]) -> Settings:
    parts: dict[str, Any] = {}
    for name, change in changes.items():
        adapter = _adapter(name)
        try:
            parts[name] = adapter.validate_python(merged(adapter.dump_python(getattr(base, name)), change))
        except ValidationError as e:
            errors = e.errors(include_url=False, include_context=False, include_input=False)
            first = f"{'.'.join(map(str, errors[0]['loc']))}: {errors[0]['msg']}"
            raise ValidationFailed(f"the setting '{name}' is not valid: {first}", errors=errors) from None
        _check(change, adapter.dump_python(parts[name]), (name,))
    if snippets:
        agents = parts.get("agents", base.agents)
        if twice := set(snippets) & set(agents.snippets):
            raise ValidationFailed(f"in agents.snippets and in mlflow.prompts: {', '.join(sorted(twice))}")
        parts["agents"] = agents.model_copy(update={"snippets": {**agents.snippets, **snippets}})
    return base.model_copy(update=parts)


def _files() -> tuple[Any, ...]:
    """Changes when one of the configuration files does."""
    paths = [os.environ[v] for v in ("AGENTBURST_SECRETS", "AGENTBURST_CONFIG") if os.environ.get(v)]
    return tuple((p, s.st_mtime_ns, s.st_size) for p in paths if Path(p).is_file() and (s := Path(p).stat()))


class LiveConfig:
    def __init__(
        self,
        settings: Settings,
        store: LiveStore | None,
        prompts: PromptSource | None,
        adopt: Adopt,
        uow: UowFactory,
        audit: Audit,
        skills: Any = None,
    ) -> None:
        self._base, self._store, self._prompts, self._adopt = settings, store, prompts, adopt
        self._uow, self._audit, self._skills = uow, audit, skills
        self.settings = settings
        """What is in use, with references instead of secrets."""
        self.changes: dict[str, Any] = {}
        self._seen: tuple[Any, ...] = (_files() if store else (), {}, {})
        self._lock = asyncio.Lock()
        self._task: asyncio.Task[None] | None = None

    @property
    def version(self) -> int:
        return self._seen[1].get(SETTINGS, 0)

    async def start(self) -> None:
        """What was changed must hold from the first run on, so without it the application does not start."""
        try:
            await self.refresh()
        except ValidationFailed as e:
            raise RuntimeError(
                f"the changes kept in live_config do not fit: {e.message}. `wallet-assistant-admin config --rollback` goes back"
            ) from e
        self._task = asyncio.create_task(self._keep_fresh())

    async def close(self) -> None:
        if self._task:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)

    async def _keep_fresh(self) -> None:
        said = ""
        while True:
            await asyncio.sleep(self._base.live_config.refresh_seconds)
            try:
                await self.refresh()
                said = ""
            except Exception as e:  # keep what is there
                if (reason := f"{type(e).__name__}: {e}"[:300]) != said:
                    log.error(
                        "the configuration could not be refreshed; the old one stays",
                        extra={"reason": reason},
                    )
                    said = reason

    async def refresh(self) -> bool:
        """Take in what others changed: in the store, in the configuration files, in MLflow."""
        async with self._lock:
            prompts = await self._prompts.load() if self._prompts else {}
            files, versions = self._seen[0], {}
            if self._store:
                files, versions = await asyncio.to_thread(_files), await self._store.newest()
            seen = (files, versions, prompts)
            if seen == self._seen:
                return False
            base = self._base
            if files != self._seen[0]:
                fresh = await asyncio.to_thread(Settings)
                base = base.model_copy(
                    update={n: getattr(fresh, n) for n in LIVE_SECTIONS if n in Settings.model_fields}
                )
            entry = await self._store.read(SETTINGS) if self._store and SETTINGS in versions else None
            changes = entry.value if entry else {}
            settings = combined(base, changes, prompts)
            use = await self._adopt(settings)
            use()
            self._base, self.settings, self.changes, self._seen = base, settings, changes, seen
            log.info("configuration refreshed", extra={"version": self.version, "prompts": sorted(prompts)})
            if self._skills:
                await self._skills.refresh()
            return True

    # --- settings ---

    def _kept(self) -> LiveStore:
        if not self._store:
            raise NotFound("features.live_config is off")
        return self._store

    def view(self) -> dict[str, Any]:
        allowed = [n for n in self._base.live_config.sections if n in Settings.model_fields]
        in_use = {n: _adapter(n).dump_python(getattr(self.settings, n), mode="json") for n in allowed}
        return {"version": self.version, "changes": self.changes, "in_use": in_use}

    async def change(self, p: Principal, patch: dict[str, Any], expected: int | None) -> dict[str, Any]:
        if closed := set(patch) - set(self._base.live_config.sections):
            raise ValidationFailed(
                f"not in live_config.sections: {', '.join(sorted(closed))}",
                available=sorted(self._base.live_config.sections),
            )
        if "models" in (patch.get("guardrails") or {}) and "llm" not in self._base.live_config.sections:
            raise ValidationFailed(
                "guardrails.models decides where texts are sent, so it needs llm in live_config.sections"
            )
        async with self._lock:
            entry = await self._kept().read(SETTINGS)
            value = merged(entry.value if entry else {}, patch)
            return await self._save(
                p, entry, {k: v for k, v in value.items() if v != {}}, expected, "config.changed"
            )

    async def rollback(self, p: Principal, version: int) -> dict[str, Any]:
        async with self._lock:
            store = self._kept()
            old = await store.read(SETTINGS, version) if version else LiveVersion(SETTINGS, 0, {}, "")
            if not old:
                raise NotFound("there is no such version")
            return await self._save(p, await store.read(SETTINGS), old.value, None, "config.rolled_back")

    async def _save(
        self,
        p: Principal,
        entry: LiveVersion | None,
        value: dict[str, Any],
        expected: int | None,
        action: str,
    ) -> dict[str, Any]:
        number = entry.version if entry else 0
        if expected is not None and expected != number:
            raise PreconditionFailed("the configuration changed since you read it", current_version=number)
        settings = combined(self._base, value, self._seen[2])
        use = await self._adopt(settings)  # refuses it before anything is kept
        await self._kept().add(LiveVersion(SETTINGS, number + 1, value, p.subject))
        use()
        self.settings, self.changes = settings, value
        self._seen = (self._seen[0], {**self._seen[1], SETTINGS: number + 1}, self._seen[2])
        await self._record(
            p, action, "config:settings", version=number + 1, sections=", ".join(sorted(value))
        )
        return self.view()

    async def history(self, limit: int = 50) -> list[LiveVersion]:
        return await self._kept().history(SETTINGS, limit)

    async def _record(self, p: Principal, action: str, resource: str, **detail: Any) -> None:
        async with self._uow() as uow:
            await self._audit.record(uow, p.subject, action, resource, **detail)
            await uow.commit()

    # --- skills ---

    async def skills(self) -> list[dict[str, Any]]:
        """All of them; `version` is only there for the ones that were added here."""
        kept = {
            n.removeprefix(SKILL): v for n, v in (await self._kept().newest()).items() if n.startswith(SKILL)
        }
        library: SkillLibrary = self._skills
        return [{"name": n, "version": kept.get(n)} for n in library.names]

    async def skill(self, name: str) -> LiveVersion:
        entry = await self._kept().read(SKILL + name)
        if not entry or not entry.value:
            raise NotFound("no skill of this name was added through the API")
        return entry

    async def put_skill(self, p: Principal, name: str, files: dict[str, str]) -> LiveVersion:
        data, library = {f"{name}/{path}": text.encode() for path, text in files.items()}, self._skills
        if not valid(data, "the request"):
            raise ValidationFailed(
                f"not a skill: it needs a SKILL.md that begins with `name: {name}` and a `description`, and plain paths"
            )
        async with self._lock:
            entry = await self._kept().read(SKILL + name)
            if name in library.names and not (entry and entry.value):
                raise Conflict(f"the skill '{name}' comes from somewhere else; change it there")
            if sum(map(len, data.values())) > library.room:
                raise ValidationFailed(
                    "with this skill, all skills together would be larger than skills.max_mb"
                )
            if self.settings.agents.scan_notes:
                for path, text in files.items():
                    if threat := attack(text, path):
                        raise ValidationFailed(f"{path} looks like an attack on the agent: {threat}")
            return await self._save_skill(p, entry, name, {"files": files}, "skill.saved")

    async def delete_skill(self, p: Principal, name: str) -> None:
        async with self._lock:
            entry = await self._kept().read(SKILL + name)
            if not entry or not entry.value:
                raise NotFound("no skill of this name was added through the API")
            async for slug, config in current_agents(self._uow):
                if name in [
                    *config.get("skills", []),
                    *(x for s in config.get("subagents", []) for x in s.get("skills", [])),
                ]:
                    raise Conflict(f"the agent '{slug}' uses this skill")
            await self._save_skill(p, entry, name, {}, "skill.deleted")

    async def _save_skill(
        self, p: Principal, entry: LiveVersion | None, name: str, value: dict[str, Any], action: str
    ) -> LiveVersion:
        new = LiveVersion(SKILL + name, entry.version + 1 if entry else 1, value, p.subject)
        await self._kept().add(new)
        await self._skills.refresh()
        self._seen = (self._seen[0], {**self._seen[1], new.name: new.version}, self._seen[2])
        await self._record(p, action, f"skill:{name}", version=new.version)
        return new


class LiveSkills:
    """The skills added through the API, as a source of the library."""

    name = "the API"

    def __init__(self, store: LiveStore) -> None:
        self._store = store

    async def version(self) -> str:
        return repr(sorted((n, v) for n, v in (await self._store.newest()).items() if n.startswith(SKILL)))

    async def files(self) -> dict[str, bytes]:
        out: dict[str, bytes] = {}
        for name in await self._store.newest():
            if name.startswith(SKILL) and (entry := await self._store.read(name)):
                files = entry.value.get("files", {})
                out |= {f"{name.removeprefix(SKILL)}/{path}": text.encode() for path, text in files.items()}
        return out


async def current_agents(uow_factory: UowFactory) -> AsyncGenerator[tuple[str, dict[str, Any]]]:
    """Slug and definition of every agent."""
    after = None
    while True:
        async with uow_factory() as uow:
            agents = await uow.agents.find(limit=100, after=after, deleted_at=None)
            for a in agents:
                found = await uow.agent_versions.find(limit=1, agent_id=a.id, version=a.version)
                yield a.slug, found[0].config
        if len(agents) < 100:
            return
        after = (agents[-1].created_at, agents[-1].id)
