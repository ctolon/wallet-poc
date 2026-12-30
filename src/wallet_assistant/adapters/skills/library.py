"""The skills agents can use: the ones in this project, and the ones of `skills.sources`, copied to a local folder."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import shutil
import tempfile
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Protocol

import yaml

log = logging.getLogger(__name__)
OWN = Path(__file__).parents[2] / "skills"
_NAME = re.compile(r"[a-z0-9]+(-[a-z0-9]+)*")


class SkillSource(Protocol):
    name: str

    async def version(self) -> str:
        """Changes when the files change; cheaper than reading them."""
        ...

    async def files(self) -> dict[str, bytes]:
        """Paths such as `my-skill/SKILL.md`."""
        ...


def _own_files() -> dict[str, bytes]:
    return {
        p.relative_to(OWN).as_posix(): p.read_bytes()
        for p in OWN.rglob("*")
        if p.is_file() and "__pycache__" not in p.parts
    }


def valid(files: Mapping[str, bytes], source: str) -> dict[str, bytes]:
    """Only whole skills with a name and a description. Paths that leave the folder of their skill are refused."""
    out: dict[str, bytes] = {}
    for skill in sorted(
        {path.split("/")[0] for path in files if path.endswith("/SKILL.md") and path.count("/") == 1}
    ):
        try:
            _, header, _ = files[f"{skill}/SKILL.md"].decode().split("---", 2)
            about = yaml.safe_load(header)
            if not (_NAME.fullmatch(skill) and about["name"] == skill and about["description"]):
                raise ValueError("`name` must be the name of the folder, and `description` must not be empty")
            own = {p: data for p, data in files.items() if p.startswith(f"{skill}/")}
            if any(part in ("", ".", "..") or "\\" in part for p in own for part in p.split("/")):
                raise ValueError("a path leaves the folder")
        except (ValueError, KeyError, TypeError, yaml.YAMLError) as e:
            log.warning(
                "a skill was left out", extra={"skill": skill[:80], "source": source, "reason": str(e)[:200]}
            )
            continue
        out |= own
    return out


class SkillLibrary:
    """Every state of the skills is a folder of its own, so a run never sees a skill change while it reads it."""

    def __init__(
        self,
        sources: Sequence[SkillSource],
        refresh_seconds: float,
        max_bytes: int,
        kept_in: str | None = None,
    ) -> None:
        self._sources, self._refresh_seconds, self._max, self._kept_in = (
            sources,
            refresh_seconds,
            max_bytes,
            kept_in,
        )
        self.folder = OWN
        self._versions: list[str] = []
        self._old: list[Path] = []
        self._task: asyncio.Task[None] | None = None
        self._lock = asyncio.Lock()

    @property
    def names(self) -> list[str]:
        return sorted(p.parent.name for p in self.folder.glob("*/SKILL.md"))

    @property
    def room(self) -> int:
        """Bytes that more skills may have."""
        return self._max - sum(p.stat().st_size for p in self.folder.rglob("*") if p.is_file())

    def path(self, name: str) -> Path:
        return self.folder / name

    async def start(self) -> None:
        """Without its sources the application does not start: an agent without its skills would answer wrongly."""
        if self._sources:
            self._temporary = await asyncio.to_thread(self._own_folder)
            await self.refresh()
            if self._refresh_seconds:
                self._task = asyncio.create_task(self._keep_fresh())

    def _own_folder(self) -> Path:
        if self._kept_in:
            Path(self._kept_in).mkdir(parents=True, exist_ok=True)
        return Path(tempfile.mkdtemp(prefix="skills-", dir=self._kept_in)).resolve()

    async def refresh(self) -> bool:
        async with self._lock:
            return await self._refresh()

    async def _refresh(self) -> bool:
        versions = [await s.version() for s in self._sources]
        if versions == self._versions:
            return False
        found, origin = await asyncio.to_thread(_own_files), {}
        origin = {path.split("/")[0]: "this project" for path in found}
        for s in self._sources:
            files = valid(await s.files(), s.name)
            for skill in {path.split("/")[0] for path in files}:
                if skill in origin:
                    raise RuntimeError(f"the skill '{skill}' is in {origin[skill]} and in {s.name}")
                origin[skill] = s.name
            found |= files
        if sum(map(len, found.values())) > self._max:
            raise RuntimeError(f"the skills are larger than skills.max_mb ({self._max // 2**20})")
        self.folder, old = await asyncio.to_thread(self._write, found), self.folder
        self._versions = versions
        log.info("skills loaded", extra={"skills": self.names})
        if old not in (OWN, self.folder):
            self._old.append(old)  # runs may still read it
            while len(self._old) > 2:
                await asyncio.to_thread(shutil.rmtree, self._old.pop(0), True)
        return True

    def _write(self, files: dict[str, bytes]) -> Path:
        digest = hashlib.sha256()
        for path, data in sorted(files.items()):
            digest.update(f"{path}\0{len(data)}\0".encode() + data)
        folder = self._temporary / digest.hexdigest()[:16]
        if folder in self._old:
            self._old.remove(folder)
        for path, data in files.items():
            target = folder / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        return folder

    async def _keep_fresh(self) -> None:
        while True:
            await asyncio.sleep(self._refresh_seconds)
            try:
                await self.refresh()
            except Exception as e:  # keep what is there
                log.warning(
                    "the skills could not be refreshed", extra={"reason": f"{type(e).__name__}: {e}"[:300]}
                )

    async def close(self) -> None:
        if self._task:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
        if self._sources:
            await asyncio.to_thread(shutil.rmtree, self._temporary, True)
