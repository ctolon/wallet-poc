"""The script behind .github/workflows/update-dependencies.yml and `make update`."""

import importlib.util
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location(
    "update_packages", Path(__file__).parents[2] / "scripts/update_packages.py"
)
script = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
spec.loader.exec_module(script)  # type: ignore[union-attr]

PROJECT = '[project]\ndependencies = ["pinned[extra,b]==1.0", "ranged>=1.0,<2", "pinned-other==1.0"]\n'


def lock_text(**versions: str) -> str:
    return "".join(f'[[package]]\nname = "{n}"\nversion = "{v}"\n' for n, v in versions.items())


@pytest.fixture
def root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(script, "HARNESS", ["pinned", "ranged", "absent"])
    (tmp_path / "pyproject.toml").write_text(PROJECT)
    (tmp_path / "uv.lock").write_text(lock_text(pinned="1.0", ranged="1.0", small="1.0"))
    return tmp_path


def test_only_the_exact_pin_moves(root: Path) -> None:
    def lock(names: list[str]) -> bool:
        (root / "uv.lock").write_text(lock_text(pinned="2.0", ranged="1.5", small="1.1"))
        return names == ["pinned", "ranged"]

    text = script.update(root, lock, {"pinned": "2.0", "ranged": "3.0"}.__getitem__)
    assert (root / "pyproject.toml").read_text() == PROJECT.replace("b]==1.0", "b]==2.0")
    assert "| pinned | 1.0 | 2.0 |" in text and "ranged 3.0 is out, the project has 1.5" in text
    assert "Other packages: 1<" in text and "| small | 1.0 | 1.1 |" in text


def test_nothing_new(root: Path) -> None:
    assert script.update(root, lambda names: True, lambda name: "1.0") is None


def test_a_package_that_does_not_fit_stays(root: Path) -> None:
    def lock(names: list[str]) -> bool:
        (root / "uv.lock").write_text(lock_text(pinned="1.0", ranged="1.5", small="1.0"))
        return "pinned" not in names

    text = script.update(root, lock, lambda name: "2.0")
    assert (root / "pyproject.toml").read_text() == PROJECT
    assert "| ranged | 1.0 | 1.5 |" in text and "do not fit together:\n\n- pinned 2.0" in text
