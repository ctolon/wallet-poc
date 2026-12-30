"""Skills from other places: GitHub, GitLab and the database. S3 is in tests/contract/test_storage.py."""

from __future__ import annotations

import io
import tarfile
from pathlib import Path
from typing import Any

import httpx
import pytest

from tests.conftest import running
from wallet_assistant.adapters.skills.library import SkillLibrary, valid
from wallet_assistant.adapters.skills.sources import DatabaseSource, GitSource
from wallet_assistant.config.settings import SkillSourceSettings
from wallet_assistant.domain.models import new_id


def skill(name: str, text: str = "Say hello.") -> bytes:
    return f"---\nname: {name}\ndescription: Use it for {name}.\n---\n\n{text}\n".encode()


def archive(files: dict[str, bytes]) -> bytes:
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as tar:
        for path, data in files.items():
            info = tarfile.TarInfo(f"repo-abc123/{path}")
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
        link = tarfile.TarInfo("repo-abc123/ai/greeter/link.md")
        link.type, link.linkname = tarfile.SYMTYPE, "/etc/passwd"
        tar.addfile(link)
    return out.getvalue()


class Repository:
    """Answers as GitHub or GitLab do."""

    def __init__(self, kind: str) -> None:
        self.kind, self.commit, self.downloads = kind, "c1", 0
        self.files = {
            "ai/greeter/SKILL.md": skill("greeter"),
            "ai/greeter/scripts/a.py": b"print(1)",
            "README.md": b"x",
        }

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.raw_path.decode()
        if self.kind == "github":
            assert request.url.host == "codeload.test" or request.headers["authorization"] == "Bearer t0ken"
            if path == "/repos/acme/skills/commits/main":
                return httpx.Response(200, text=self.commit)
            if path == f"/repos/acme/skills/tarball/{self.commit}":
                return httpx.Response(302, headers={"location": "https://codeload.test/x"})
            assert request.url.host == "codeload.test" and "authorization" not in request.headers
        else:
            assert request.headers["private-token"] == "t0ken"
            base = "/api/v4/projects/acme%2Fskills/repository"
            if path == f"{base}/commits/main":
                return httpx.Response(200, json={"id": self.commit})
            assert path == f"{base}/archive.tar.gz?sha={self.commit}", path
        self.downloads += 1
        return httpx.Response(200, content=archive(self.files))


@pytest.mark.parametrize("kind", ["github", "gitlab"])
async def test_a_repository_is_read_and_kept_fresh(kind: str) -> None:
    repository = Repository(kind)
    s = SkillSourceSettings.model_validate(
        {
            "type": kind,
            "repository": "acme/skills",
            "path": "ai",
            "token": "t0ken",
            "url": f"https://{kind}.test",
        }
    )
    library = SkillLibrary([GitSource(s, 5, 10**6, httpx.MockTransport(repository))], 0, 10**6)
    await library.start()
    try:
        assert library.names == ["example-report", "greeter"]
        assert (library.path("greeter") / "scripts/a.py").read_text() == "print(1)"
        assert not (library.path("greeter") / "link.md").exists()
        before = library.path("greeter")
        assert not await library.refresh() and repository.downloads == 1

        repository.commit, repository.files["ai/greeter/SKILL.md"] = "c2", skill("greeter", "Say goodbye.")
        assert await library.refresh() and "goodbye" in (library.path("greeter") / "SKILL.md").read_text()
        assert (
            "hello" in (before / "SKILL.md").read_text()
        )  # a run that started earlier still reads the old one

        repository.commit, repository.files["ai/example-report/SKILL.md"] = "c3", skill("example-report")
        with pytest.raises(RuntimeError, match="'example-report' is in this project and in"):
            await library.refresh()
        assert library.names == ["example-report", "greeter"]
    finally:
        folder = library.folder
        await library.close()
    assert not folder.exists()


async def test_a_refused_token_stops_the_start() -> None:
    s = SkillSourceSettings(type="github", repository="acme/skills")
    source = GitSource(s, 5, 10**6, httpx.MockTransport(lambda _: httpx.Response(404)))
    with pytest.raises(RuntimeError, match="answered 404; check repository, ref and token"):
        await SkillLibrary([source], 0, 10**6).start()


def test_broken_skills_are_left_out() -> None:
    files = {
        "good/SKILL.md": skill("good"),
        "other-name/SKILL.md": skill("good"),
        "no-header/SKILL.md": b"hello",
        "escape/SKILL.md": skill("escape"),
        "escape/../../x": b"",
        "notes/readme.md": b"",
    }
    assert set(valid(files, "test")) == {"good/SKILL.md"}


async def test_an_agent_uses_a_skill_from_the_database(make_settings: Any, user: str) -> None:
    settings = make_settings(skills={"sources": [{"type": "postgres"}], "refresh_seconds": 0.1})
    name = f"db-{new_id()[:8].lower()}"
    async with running(settings, worker=False) as api:
        body: dict[str, Any] = {"slug": name, "name": "x", "config": {"system_prompt": "x", "skills": [name]}}
        assert (await api.http.post("/v1/agents", headers=api.admin, json=body)).status_code == 422
        source = DatabaseSource(api.c.engine)
        await source.put(name, {"SKILL.md": skill(name)})
        await api.eventually(lambda: name in api.c.skills.names)
        assert (await api.http.post("/v1/agents", headers=api.admin, json=body)).status_code == 201
        run = await api.ask(api.as_(user), "hello", name)
        assert run["status"] == "succeeded"
        facts = (await api.http.get("/v1/admin/harness", headers=api.admin)).json()
        assert name in facts["skills"] and facts["agents"][name]["skills"] == [name]
        assert await source.delete(name) and not await source.delete(name)
        await api.eventually(lambda: name not in api.c.skills.names)


def test_the_folder_of_a_new_project_is_valid() -> None:
    own = Path("src/wallet_assistant/skills")
    files = {p.relative_to(own).as_posix(): p.read_bytes() for p in own.rglob("*") if p.is_file()}
    assert {p.split("/")[0] for p in valid(files, "own")} == {
        p.name for p in own.iterdir() if (p / "SKILL.md").exists()
    }
