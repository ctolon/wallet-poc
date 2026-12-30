"""Where skills come from besides this project. Skills are instructions and code for your agents: use only places you trust."""

from __future__ import annotations

import asyncio
import hashlib
import io
import os
import tarfile
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from wallet_assistant.adapters.extras import needs
from wallet_assistant.adapters.persistence.tables import skills as table
from wallet_assistant.adapters.skills.library import SkillLibrary, SkillSource
from wallet_assistant.config.settings import SkillSettings, SkillSourceSettings
from wallet_assistant.domain.models import now


def _inside(path: str, folder: str) -> str | None:
    """The path below `folder`, or None when it is somewhere else."""
    folder = folder.strip("/")
    if not folder:
        return path
    return path.removeprefix(f"{folder}/") if path.startswith(f"{folder}/") else None


def unpack(archive: bytes, folder: str, max_bytes: int) -> dict[str, bytes]:
    """Regular files only. GitHub and GitLab put everything into one folder named after the commit."""
    out: dict[str, bytes] = {}
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as tar:
        left = max_bytes
        for member in tar:
            path = _inside(member.name.partition("/")[2], folder)
            if not member.isfile() or not path or "/" not in path:
                continue
            left -= member.size
            if left < 0:
                raise RuntimeError("the skills are larger than skills.max_mb")
            file = tar.extractfile(member)
            out[path] = file.read() if file else b""
    return out


class GitSource:
    """A folder of a repository, read through the API of GitHub or GitLab. No git is needed."""

    def __init__(self, s: SkillSourceSettings, timeout: float, max_bytes: int, transport: Any = None) -> None:
        self._s, self._max = s, max_bytes
        self.name = f"{s.type}:{s.repository}"
        token = s.token.get_secret_value() if s.token else ""
        if s.type == "github":
            self._base = f"{(s.url or 'https://api.github.com').rstrip('/')}/repos/{s.repository}"
            headers = {"Authorization": f"Bearer {token}"} if token else {}
        else:
            project = quote(s.repository, safe="")
            self._base = f"{(s.url or 'https://gitlab.com').rstrip('/')}/api/v4/projects/{project}/repository"
            headers = {"PRIVATE-TOKEN": token} if token else {}
        # The archive may be on another host. httpx drops Authorization there, but not a header of GitLab's own.
        self._http = httpx.AsyncClient(
            headers=headers, timeout=timeout, follow_redirects=s.type == "github", transport=transport
        )
        self._commit = ""

    async def _get(self, path: str, **kw: Any) -> httpx.Response:
        reply = await self._http.get(self._base + path, **kw)
        if not reply.is_success:
            raise RuntimeError(f"{self.name} answered {reply.status_code}; check repository, ref and token")
        return reply

    async def version(self) -> str:
        ref = quote(self._s.ref, safe="")
        if self._s.type == "github":
            self._commit = (
                await self._get(f"/commits/{ref}", headers={"Accept": "application/vnd.github.sha"})
            ).text.strip()
        else:
            self._commit = (await self._get(f"/commits/{ref}")).json()["id"]
        return self._commit

    async def files(self) -> dict[str, bytes]:
        if self._s.type == "github":
            reply = await self._get(f"/tarball/{self._commit}")
        else:
            reply = await self._get("/archive.tar.gz", params={"sha": self._commit})
        return await asyncio.to_thread(unpack, reply.content, self._s.path, self._max)


class S3Source:
    """A prefix of a bucket. Without keys boto3 finds them itself, such as an IAM role."""

    def __init__(self, s: SkillSourceSettings, timeout: float, max_bytes: int) -> None:
        with needs("skills from s3", "s3"):
            import boto3
            from botocore.config import Config

        self._s, self._max, self.name = s, max_bytes, f"s3:{s.bucket}"
        self._prefix = f"{s.path.strip('/')}/" if s.path.strip("/") else ""
        self._client: Any = boto3.client(
            "s3", endpoint_url=s.url, region_name=s.region, config=Config(
                s3={"addressing_style": "path"} if s.url else {}, connect_timeout=5, read_timeout=timeout, retries={"max_attempts": 3},
            ),
            aws_access_key_id=s.access_key.get_secret_value() if s.access_key else None,
            aws_secret_access_key=s.secret_key.get_secret_value() if s.secret_key else None,
        )  # fmt: skip

    def _list(self) -> list[dict[str, Any]]:
        pages = self._client.get_paginator("list_objects_v2").paginate(
            Bucket=self._s.bucket, Prefix=self._prefix
        )
        return [x for page in pages for x in page.get("Contents", []) if not x["Key"].endswith("/")]

    async def version(self) -> str:
        found = await asyncio.to_thread(self._list)
        return hashlib.sha256(repr([(x["Key"], x["ETag"]) for x in found]).encode()).hexdigest()

    async def files(self) -> dict[str, bytes]:
        def read() -> dict[str, bytes]:
            found = self._list()
            if sum(x["Size"] for x in found) > self._max:
                raise RuntimeError("the skills are larger than skills.max_mb")
            get = self._client.get_object
            return {
                x["Key"].removeprefix(self._prefix): get(Bucket=self._s.bucket, Key=x["Key"])["Body"].read()
                for x in found
            }

        return await asyncio.to_thread(read)


class FolderSource:
    """A folder on this machine, such as a mounted volume: one with several skills in it, or a single skill."""

    def __init__(self, s: SkillSourceSettings, max_bytes: int) -> None:
        given = Path(s.path).expanduser().absolute()
        self._root, self._max = given.parent if given.name == "SKILL.md" else given, max_bytes
        self.name = f"folder:{self._root}"

    def _found(self) -> dict[str, Path]:
        """Links are followed, because Kubernetes mounts files as links. Hidden names are left out."""
        single, out, seen = (self._root / "SKILL.md").is_file(), dict[str, Path](), set[str]()
        for folder, folders, files in os.walk(self._root, followlinks=True):
            real = os.path.realpath(folder)
            folders[:] = [] if real in seen else [f for f in folders if f[0] != "." and f != "__pycache__"]
            seen.add(real)
            for name in files:
                file = Path(folder, name)
                if name[0] != "." and file.is_file():
                    path = file.relative_to(self._root).as_posix()
                    out[f"{self._root.name}/{path}" if single else path] = file
        if not any(p.endswith("/SKILL.md") for p in out):
            raise RuntimeError(f"there is no skill in {self._root}")
        return out

    async def version(self) -> str:
        def look() -> str:
            stats = {path: file.stat() for path, file in sorted(self._found().items())}
            return repr([(path, s.st_size, s.st_mtime_ns) for path, s in stats.items()])

        return await asyncio.to_thread(look)

    async def files(self) -> dict[str, bytes]:
        def read() -> dict[str, bytes]:
            found = self._found()
            if sum(f.stat().st_size for f in found.values()) > self._max:
                raise RuntimeError("the skills are larger than skills.max_mb")
            return {path: file.read_bytes() for path, file in found.items()}

        return await asyncio.to_thread(read)


class DatabaseSource:
    """The table `skills` of the application's own database, filled with `wallet-assistant-admin skills`."""

    name = "the database"

    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def version(self) -> str:
        async with self._engine.connect() as c:
            rows = await c.execute(sa.select(table.c.id, table.c.sha256).order_by(table.c.id))
            return repr([tuple(r) for r in rows])

    async def files(self) -> dict[str, bytes]:
        async with self._engine.connect() as c:
            rows = (await c.execute(sa.select(table.c.id, table.c.archive))).all()
        out: dict[str, bytes] = {}
        for name, archive in rows:
            out |= {f"{name}/{path}": data for path, data in _unzip(archive).items()}
        return out

    async def put(self, name: str, files: dict[str, bytes]) -> None:
        archive = _zip(files)
        values = {"archive": archive, "sha256": hashlib.sha256(archive).hexdigest(), "created_at": now()}
        async with self._engine.begin() as c:
            await c.execute(table.delete().where(table.c.id == name))
            await c.execute(table.insert().values(id=name, **values))

    async def delete(self, name: str) -> bool:
        async with self._engine.begin() as c:
            return bool((await c.execute(table.delete().where(table.c.id == name))).rowcount)


def _zip(files: dict[str, bytes]) -> bytes:
    import zipfile

    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for path, data in sorted(files.items()):
            z.writestr(
                zipfile.ZipInfo(path), data
            )  # without the time, so the same files give the same archive
    return out.getvalue()


def _unzip(archive: bytes) -> dict[str, bytes]:
    import zipfile

    with zipfile.ZipFile(io.BytesIO(archive)) as z:
        return {x.filename: z.read(x) for x in z.infolist()}


def library(s: SkillSettings, engine: AsyncEngine, *more: SkillSource) -> SkillLibrary:
    max_bytes = s.max_mb * 2**20

    def source(x: SkillSourceSettings) -> SkillSource:
        if x.type == "postgres":
            return DatabaseSource(engine)
        if x.type == "filesystem":
            return FolderSource(x, max_bytes)
        return S3Source(x, s.timeout, max_bytes) if x.type == "s3" else GitSource(x, s.timeout, max_bytes)

    return SkillLibrary([*(source(x) for x in s.sources), *more], s.refresh_seconds, max_bytes, s.folder)
