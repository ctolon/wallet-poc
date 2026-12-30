"""Places that a knowledge base is kept in step with. Each lists its files with a version, so that only changed ones are read."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import stat
import xml.etree.ElementTree as ElementTree
from collections.abc import Callable
from pathlib import Path
from typing import Any, ClassVar
from urllib.parse import quote, urljoin, urlsplit

import httpx

from wallet_assistant.adapters.extras import needs
from wallet_assistant.application.ports import DocumentSource, RemoteFile
from wallet_assistant.config.settings import DocumentSourceSettings

CONNECTORS: dict[str, Callable[[DocumentSourceSettings], DocumentSource]] = {}


def connector(type_: str) -> Callable[[Any], Any]:
    """Adds a kind of source of your own; its settings are in `options`."""

    def register(factory: Any) -> Any:
        CONNECTORS[type_] = factory
        return factory

    return register


def connect(s: DocumentSourceSettings) -> DocumentSource:
    if s.type not in CONNECTORS:
        raise RuntimeError(
            f"there is no document source of type '{s.type}'; there are: {', '.join(sorted(CONNECTORS))}"
        )
    return CONNECTORS[s.type](s)


@connector("filesystem")
class FolderDocuments:
    """A folder on this machine, such as a mounted network drive."""

    def __init__(self, s: DocumentSourceSettings) -> None:
        self._root = Path(s.path).expanduser().absolute()

    async def files(self) -> list[RemoteFile]:
        def look() -> list[RemoteFile]:
            if not self._root.is_dir():  # a drive that is not mounted must not look like an empty one
                raise RuntimeError(f"there is no folder {self._root}")
            out, seen = list[RemoteFile](), set[str]()
            for folder, folders, names in os.walk(self._root, followlinks=True, onerror=_raise):
                real = os.path.realpath(folder)
                folders[:] = [] if real in seen else [f for f in folders if f[0] != "."]
                seen.add(real)
                for name in names:
                    file = Path(folder, name)
                    if name[0] == ".":
                        continue
                    try:
                        about = file.stat()  # any other error stops the sync: what cannot be read is not gone
                    except FileNotFoundError:  # a link to nowhere
                        continue
                    if stat.S_ISREG(about.st_mode):
                        out.append(
                            RemoteFile(
                                file.relative_to(self._root).as_posix(),
                                f"{about.st_size}-{about.st_mtime_ns}",
                                about.st_size,
                            )
                        )
            return out

        return await asyncio.to_thread(look)

    async def read(self, file: RemoteFile) -> bytes:
        return await asyncio.to_thread((self._root / file.path).read_bytes)

    async def close(self) -> None: ...


def _raise(e: OSError) -> None:
    raise e


@connector("s3")
class S3Documents:
    """A prefix of a bucket on S3 or a server that speaks its protocol. Without keys boto3 finds them itself, such as an IAM role."""

    def __init__(self, s: DocumentSourceSettings) -> None:
        with needs("documents from s3", "s3"):
            import boto3
            from botocore.config import Config

        self._bucket, self._prefix = s.bucket, f"{s.path.strip('/')}/" if s.path.strip("/") else ""
        self._client: Any = boto3.client(
            "s3", endpoint_url=s.url, region_name=s.region, config=Config(
                s3={"addressing_style": "path"} if s.url else {}, connect_timeout=5, read_timeout=s.timeout, retries={"max_attempts": 3},
            ),
            aws_access_key_id=s.access_key.get_secret_value() if s.access_key else None,
            aws_secret_access_key=s.secret_key.get_secret_value() if s.secret_key else None,
        )  # fmt: skip

    async def files(self) -> list[RemoteFile]:
        def look() -> list[RemoteFile]:
            pages = self._client.get_paginator("list_objects_v2").paginate(
                Bucket=self._bucket, Prefix=self._prefix
            )
            found = (x for page in pages for x in page.get("Contents", []) if not x["Key"].endswith("/"))
            return [RemoteFile(x["Key"].removeprefix(self._prefix), x["ETag"], x["Size"]) for x in found]

        return await asyncio.to_thread(look)

    async def read(self, file: RemoteFile) -> bytes:
        def fetch() -> bytes:
            return self._client.get_object(Bucket=self._bucket, Key=self._prefix + file.path)["Body"].read()

        return await asyncio.to_thread(fetch)

    async def close(self) -> None:
        self._client.close()


class _Http:
    """What the sources behind a web API have in common."""

    def __init__(
        self, s: DocumentSourceSettings, headers: dict[str, str] | None = None, transport: Any = None
    ) -> None:
        self._s = s
        self._http = httpx.AsyncClient(
            headers=headers, timeout=s.timeout, transport=transport or httpx.AsyncHTTPTransport(retries=2)
        )

    async def _get(self, url: str, **kw: Any) -> httpx.Response:
        for attempt in range(4):
            reply = await self._http.get(url, **kw)
            if reply.status_code not in (429, 502, 503, 504) or attempt == 3:
                break
            wait = reply.headers.get("retry-after", "")
            await asyncio.sleep(min(int(wait) if wait.isdigit() else 2**attempt, 30))
        if not reply.is_success:  # pyright: ignore[reportPossiblyUnboundVariable]
            raise RuntimeError(f"{urlsplit(url).netloc} answered {reply.status_code}")  # pyright: ignore[reportPossiblyUnboundVariable]
        return reply  # pyright: ignore[reportPossiblyUnboundVariable]

    async def close(self) -> None:
        await self._http.aclose()


def _below(path: str, folder: str) -> str | None:
    folder = folder.strip("/")
    if not folder:
        return path
    return path.removeprefix(f"{folder}/") if path.startswith(f"{folder}/") else None


@connector("github")
class GitHubDocuments(_Http):
    """A folder of a repository, through the API. The version of a file is its blob, so a commit elsewhere changes nothing."""

    def __init__(self, s: DocumentSourceSettings, transport: Any = None) -> None:
        super().__init__(
            s, {"Authorization": f"Bearer {s.token.get_secret_value()}"} if s.token else {}, transport
        )
        self._base = f"{(s.url or 'https://api.github.com').rstrip('/')}/repos/{s.repository}"

    async def files(self) -> list[RemoteFile]:
        tree = (
            await self._get(
                f"{self._base}/git/trees/{quote(self._s.ref, safe='')}", params={"recursive": "1"}
            )
        ).json()
        if tree.get("truncated"):  # the rest would look deleted
            raise RuntimeError("the repository is too large to be listed at once")
        found = ((_below(x["path"], self._s.path), x) for x in tree["tree"] if x["type"] == "blob")
        return [RemoteFile(path, x["sha"], x.get("size")) for path, x in found if path]

    async def read(self, file: RemoteFile) -> bytes:
        return (
            await self._get(
                f"{self._base}/git/blobs/{file.version}",
                headers={"Accept": "application/vnd.github.raw+json"},
            )
        ).content


@connector("gitlab")
class GitLabDocuments(_Http):
    def __init__(self, s: DocumentSourceSettings, transport: Any = None) -> None:
        super().__init__(s, {"PRIVATE-TOKEN": s.token.get_secret_value()} if s.token else {}, transport)
        self._base = f"{(s.url or 'https://gitlab.com').rstrip('/')}/api/v4/projects/{quote(s.repository, safe='')}/repository"

    async def files(self) -> list[RemoteFile]:
        out, page = list[RemoteFile](), "1"
        while page:
            wanted = {
                "recursive": "true",
                "per_page": "100",
                "ref": self._s.ref,
                "path": self._s.path.strip("/"),
                "page": page,
            }
            reply = await self._get(f"{self._base}/tree", params=wanted)
            found = ((_below(x["path"], self._s.path), x) for x in reply.json() if x["type"] == "blob")
            out += [RemoteFile(path, x["id"]) for path, x in found if path]
            page = reply.headers.get("x-next-page", "")
        return out

    async def read(self, file: RemoteFile) -> bytes:
        return (await self._get(f"{self._base}/blobs/{file.version}/raw")).content


@connector("google_drive")
class GoogleDriveDocuments(_Http):
    """A folder with everything below it, read by a service account that the folder is shared with."""

    FOLDER = "application/vnd.google-apps.folder"
    EXPORT: ClassVar = {  # Google's own documents have no content of their own
        "application/vnd.google-apps.document": (
            ".docx",
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        ),
        "application/vnd.google-apps.spreadsheet": (
            ".xlsx",
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        ),
        "application/vnd.google-apps.presentation": (
            ".pptx",
            "application/vnd.openxmlformats-officedocument.presentationml.presentation",
        ),
    }

    def __init__(self, s: DocumentSourceSettings, transport: Any = None, credentials: Any = None) -> None:
        super().__init__(s, transport=transport)
        self._base, self._found = (
            f"{(s.url or 'https://www.googleapis.com').rstrip('/')}/drive/v3/files",
            dict[str, dict[str, Any]](),
        )
        self._credentials = credentials
        if credentials is None:
            with needs("documents from google_drive", "google_drive"):
                from google.oauth2.service_account import Credentials
            about = json.loads(s.credentials.get_secret_value()) if s.credentials else {}
            self._credentials = Credentials.from_service_account_info(
                about, scopes=["https://www.googleapis.com/auth/drive.readonly"]
            )

    async def _signed_in(self) -> dict[str, str]:
        if not self._credentials.valid:
            from google.auth.transport.requests import Request

            await asyncio.to_thread(self._credentials.refresh, Request())
        return {"Authorization": f"Bearer {self._credentials.token}"}

    async def files(self) -> list[RemoteFile]:
        out, folders, seen = list[RemoteFile](), [(self._s.path, "")], {self._s.path}
        while folders:
            folder, prefix = folders.pop()
            token: str | None = ""
            while token is not None:
                wanted = {
                    "q": f"'{folder}' in parents and trashed = false", "pageSize": "1000", "supportsAllDrives": "true", "includeItemsFromAllDrives": "true",
                    "fields": "nextPageToken, incompleteSearch, files(id, name, mimeType, md5Checksum, modifiedTime, size)", **({"pageToken": token} if token else {}),
                }  # fmt: skip
                reply = (await self._get(self._base, params=wanted, headers=await self._signed_in())).json()
                if reply.get("incompleteSearch"):
                    raise RuntimeError("Google Drive did not list everything")
                for x in reply["files"]:
                    path = prefix + x["name"].replace("/", "_")
                    if x["mimeType"] == self.FOLDER:
                        if x["id"] not in seen:
                            seen.add(x["id"])
                            folders.append((x["id"], f"{path}/"))
                        continue
                    path += self.EXPORT.get(x["mimeType"], ("",))[0]
                    if (
                        path in self._found and self._found[path]["id"] != x["id"]
                    ):  # Drive allows the same name twice
                        stem, dot, suffix = path.rpartition(".")
                        path = f"{stem} ({x['id'][:8]}){dot}{suffix}"
                    self._found[path] = x
                    out.append(
                        RemoteFile(
                            path,
                            x.get("md5Checksum") or x["modifiedTime"],
                            int(x["size"]) if "size" in x else None,
                        )
                    )
                token = reply.get("nextPageToken")
        return out

    async def read(self, file: RemoteFile) -> bytes:
        x, headers = self._found[file.path], await self._signed_in()
        if export := self.EXPORT.get(x["mimeType"]):
            return (
                await self._get(
                    f"{self._base}/{x['id']}/export", params={"mimeType": export[1]}, headers=headers
                )
            ).content
        return (
            await self._get(
                f"{self._base}/{x['id']}",
                params={"alt": "media", "supportsAllDrives": "true"},
                headers=headers,
            )
        ).content


@connector("web")
class WebDocuments(_Http):
    """Single pages, and those that a sitemap names. Other links are not followed."""

    MOST = 5000

    def __init__(self, s: DocumentSourceSettings, transport: Any = None) -> None:
        super().__init__(s, {"User-Agent": "document-sync"}, transport)
        self._hosts = {urlsplit(u).netloc for u in [*s.urls, *s.sitemaps]}

    async def _page(self, url: str) -> httpx.Response:
        """Follows redirects, but only among the hosts in the settings."""
        for _ in range(5):
            if urlsplit(url).netloc not in self._hosts:
                raise RuntimeError(f"{url} is on another host than the addresses in the settings")
            reply = await self._http.get(url)
            if not reply.is_redirect:
                if reply.status_code in (404, 410):
                    raise LookupError(f"{url} does not exist")
                if not reply.is_success:
                    raise RuntimeError(f"{url} answered {reply.status_code}")
                return reply
            url = urljoin(url, reply.headers["location"])
        raise RuntimeError(f"{url} redirects too often")

    async def _body(self, url: str) -> bytes | None:
        """None when the page is gone, which is not an error: it leaves the knowledge base too."""
        try:
            return (await self._page(url)).content
        except LookupError:
            return None

    async def _listed(self, sitemap: str, depth: int = 0) -> dict[str, str]:
        text = (await self._page(sitemap)).text
        if "<!DOCTYPE" in text or "<!ENTITY" in text:  # entities can blow a small file up
            raise RuntimeError(f"{sitemap} is not a sitemap")
        out: dict[str, str] = {}
        for entry in ElementTree.fromstring(text):  # noqa: S314
            about = {child.tag.rpartition("}")[2]: (child.text or "").strip() for child in entry}
            if not (url := about.get("loc")) or urlsplit(url).netloc not in self._hosts:
                continue
            if entry.tag.endswith("}sitemap") and depth < 2:
                out |= await self._listed(url, depth + 1)
            elif entry.tag.endswith("}url"):
                out[url] = about.get("lastmod", "")
        return out

    async def files(self) -> list[RemoteFile]:
        pages = dict.fromkeys(self._s.urls, "")
        for sitemap in self._s.sitemaps:
            pages |= await self._listed(sitemap)
        if len(pages) > self.MOST:
            raise RuntimeError(f"more than {self.MOST} pages; use include, or several sources")
        at_once, out = asyncio.Semaphore(4), dict[str, RemoteFile]()

        async def look(url: str, changed: str) -> None:
            path = _name_of(url)
            if changed:
                out[path] = RemoteFile(path, changed, None, url)
                return
            async with at_once:  # nothing says when it changed, so its content has to
                body = await self._body(url)
            if body is None:
                return
            out[path] = RemoteFile(path, hashlib.sha256(body).hexdigest(), len(body), url)

        await asyncio.gather(*(look(url, changed) for url, changed in pages.items()))
        return list(out.values())

    async def read(self, file: RemoteFile) -> bytes:
        return (await self._page(file.address)).content


def _name_of(url: str) -> str:
    """`docs.example.com/guide/start.html`: what the answer names as the source."""
    parts = urlsplit(url)
    path = f"{parts.netloc}{parts.path.rstrip('/')}" + (f"?{parts.query}" if parts.query else "")
    return path if re.search(r"/[^/]+\.(html?|pdf|docx|pptx|xlsx|csv|txt|md)$", path) else f"{path}.html"
