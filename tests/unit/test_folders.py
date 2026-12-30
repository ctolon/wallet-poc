"""What is kept in folders instead of a server: files of agents, steps of conversations, passages and skills."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from tests.conftest import KEY
from wallet_assistant.adapters.files import write_file
from wallet_assistant.adapters.persistence.agent_folder import AgentFolder
from wallet_assistant.adapters.persistence.crypto import Cipher


@pytest.mark.parametrize("key", ["", KEY])
async def test_files_of_agents(tmp_path: Path, key: str) -> None:
    files, me = AgentFolder(tmp_path, Cipher(key)), AgentFolder.of_user("ada")
    await files.write(me, "/memories/AGENTS.md", b"likes tea")
    await files.write(me, "/memories/trips/rome.md", b"\xff\x00")
    await files.write(me, "/memories/empty/", b"")
    assert await files.paths(me) == {
        "/memories/AGENTS.md": 9,
        "/memories/empty/": 0,
        "/memories/trips/rome.md": 2,
    }
    assert await files.read(me, "/memories/AGENTS.md") == b"likes tea"
    assert await files.read(me, "/memories/trips/rome.md") == b"\xff\x00"
    assert await files.read(me, "/memories/trips") is None and await files.read(me, "/none") is None
    assert await files.paths(files.of_user("bob")) == {}
    on_disk = (tmp_path / me / "memories/AGENTS.md").read_bytes()
    assert (b"likes tea" in on_disk) == (not key)  # without encryption it is a file like any other
    assert await files.delete(me, "/memories/trips") == 1 and await files.delete(me, "/memories/trips") == 0
    assert await files.delete(me) == 1 and await files.paths(me) == {}


@pytest.mark.parametrize("path", ["/../x", "/a/../../x", "/a/.tmp-x", "/a//b", "/" + "x" * 300, "/a\0b"])
async def test_paths_of_a_model_stay_in_their_folder(tmp_path: Path, path: str) -> None:
    files = AgentFolder(tmp_path / "root", None)
    with pytest.raises(ValueError):
        await files.write("user/x", path, b"x")
    assert not (tmp_path / "x").exists()


async def test_a_link_does_not_lead_out(tmp_path: Path) -> None:
    files = AgentFolder(tmp_path / "root", None)
    await files.write("user/x", "/a", b"x")
    (tmp_path / "root/user/x/out").symlink_to(tmp_path)
    with pytest.raises(ValueError):
        await files.write("user/x", "/out/b", b"x")


async def test_a_file_cannot_become_a_folder(tmp_path: Path) -> None:
    files = AgentFolder(tmp_path, None)
    await files.write("user/x", "/a", b"x")
    with pytest.raises(ValueError, match="same name"):
        await files.write("user/x", "/a/b", b"x")
    await files.write("user/x", "/c/d", b"x")
    with pytest.raises(ValueError, match="same name"):
        await files.write("user/x", "/c", b"x")


def test_a_new_file_is_written_once(tmp_path: Path) -> None:
    assert write_file(tmp_path / "a", b"1", new=True) and not write_file(tmp_path / "a", b"2", new=True)
    assert (tmp_path / "a").read_bytes() == b"1" and [f.name for f in tmp_path.iterdir()] == ["a"]


async def test_skills_from_a_folder(tmp_path: Path) -> None:
    from wallet_assistant.adapters.skills.library import SkillLibrary
    from wallet_assistant.adapters.skills.sources import FolderSource
    from wallet_assistant.config.settings import SkillSourceSettings

    def source(path: Path) -> FolderSource:
        return FolderSource(SkillSourceSettings(type="filesystem", path=str(path)), 10_000)

    text = "---\nname: {0}\ndescription: Use it for {0}.\n---\n\nSay hello.\n"
    for name in ("greet", "part"):
        (tmp_path / "skills" / name / "scripts").mkdir(parents=True)
        (tmp_path / "skills" / name / "SKILL.md").write_text(text.format(name))
        (tmp_path / "skills" / name / "scripts/a.py").write_text("print(1)")
    (tmp_path / "skills/.git").mkdir()
    (tmp_path / "skills/.git/config").write_text("x")
    both = {f"{n}/{f}" for n in ("greet", "part") for f in ("SKILL.md", "scripts/a.py")}
    assert set(await source(tmp_path / "skills").files()) == both
    one = {"greet/SKILL.md", "greet/scripts/a.py"}
    assert set(await source(tmp_path / "skills/greet").files()) == one  # the folder of a single skill
    assert set(await source(tmp_path / "skills/greet/SKILL.md").files()) == one  # or the file itself

    library = SkillLibrary([source(tmp_path / "skills/greet")], 0, 10_000)
    await library.start()
    assert "greet" in library.names and "part" not in library.names
    (tmp_path / "skills/greet/SKILL.md").write_text(text.format("greet") + "More.")
    assert await library.refresh() and "More." in (library.path("greet") / "SKILL.md").read_text()
    await library.close()

    # Kubernetes mounts a ConfigMap as links into a hidden folder.
    mounted = tmp_path / "greet"
    (mounted / "..data").mkdir(parents=True)
    (mounted / "..data/SKILL.md").write_text(text.format("greet"))
    (mounted / "SKILL.md").symlink_to("..data/SKILL.md")
    assert set(await source(mounted).files()) == {"greet/SKILL.md"}
    with pytest.raises(ValueError, match="needs path"):
        SkillSourceSettings(type="filesystem")
    with pytest.raises(RuntimeError, match="there is no skill"):
        await source(tmp_path / "nowhere").version()


async def test_passages_are_shared_and_outlive_the_process(tmp_path: Path) -> None:
    from wallet_assistant.adapters.vector.filesystem import FilesystemVectorStore
    from wallet_assistant.application.ports import Chunk
    from wallet_assistant.config.settings import VectorSettings

    settings = VectorSettings(backend="filesystem", path=str(tmp_path))
    one, two = FilesystemVectorStore(settings), FilesystemVectorStore(settings)
    await one.start(2)
    await one.upsert(
        [
            Chunk("d-0", "kb", "d", "about tea", "d.txt", [1.0, 0.0]),
            Chunk("d-1", "kb", "d", "about rain", "d.txt", [0.0, 1.0]),
        ]
    )
    assert [h.text for h in await two.search(["kb"], [1.0, 0.1], 5)] == ["about tea", "about rain"]
    await one.upsert([Chunk("e-0", "other", "e", "about cars", "e.txt", [1.0, 0.0])])
    assert len(await two.search(["kb", "other"], [1.0, 0.0], 5)) == 3
    await one.delete("kb", "d")
    assert [h.text for h in await two.search(["kb", "other"], [1.0, 0.0], 5)] == ["about cars"]


async def test_steps_in_a_folder(tmp_path: Path) -> None:
    from wallet_assistant.adapters.persistence.checkpoint_folder import CheckpointFolder

    store = CheckpointFolder(tmp_path, Cipher(KEY))
    await store.save("t", "r1", [1])
    await store.save("t", "r1", [1, 2], {"calls": ["x"]})
    await asyncio.gather(
        *(store.save("t", "r2", [n], scope=f"/call{n}") for n in range(20))
    )  # subagents at the same time
    await store.save("t", "r2", [3])
    await store.save("t", "r2", [3, 4])
    latest = await store.latest("t")
    assert latest and (latest.run_id, latest.messages) == ("r2", [3, 4])
    assert [c.messages for c in await store.list("t", 10)] == [[3, 4], [3], [1, 2], [1]]
    assert len(list(tmp_path.glob("*/*.step"))) == 24 and await store.runs("t") == ["r1", "r2"]
    earlier, nested = await store.latest("t", run_id="r1"), await store.latest("t", "/call7", "r2")
    assert earlier and earlier.pending == {"calls": ["x"]} and nested and nested.messages == [7]
    await store.save_state("t", "s/1", "paused")
    assert await store.state("t", "s/1") == "paused" and await store.state("u", "s/1") is None
    assert not any(b"paused" in f.read_bytes() for f in tmp_path.glob("*/*.state"))
    await store.tidy("t", "r2")
    assert [c.messages for c in await store.list("t", 10)] == [[3, 4], [3], [1, 2]] and await store.state(
        "t", "s/1"
    ) is None
    assert await store.latest("t", "/call7") is None
    await store.delete("t")
    assert await store.latest("t") is None and not list(tmp_path.iterdir())
