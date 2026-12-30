"""Writes the tables in configuration.md from the code: `python docs/tables.py`; with --check it only compares.

It reads the source without importing it, so it needs no installed package. A field's meaning is its `description`.
"""

from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

DOCS = Path(__file__).parent
SETTINGS = DOCS.parent / "src/wallet_assistant/config/settings.py"
AGENT = DOCS.parent / "src/wallet_assistant/agent_runtime/config.py"
PLAIN = {"str": "text", "int": "number", "float": "number", "bool": "true or false", "SecretStr": "secret", "Any": "any value"}
LIMITS = {"ge": "at least {}", "gt": "more than {}", "le": "at most {}", "lt": "less than {}", "min_length": "at least {} long", "max_length": "at most {} long"}


class Source:
    """The classes and named types of a module."""

    def __init__(self, path: Path, *more: Path) -> None:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        others = [n for p in more for n in ast.parse(p.read_text(encoding="utf-8")).body]  # classes that this one extends
        self.classes = {n.name: n for n in (*others, *tree.body) if isinstance(n, ast.ClassDef)}
        self.names = {t.id: n.value for n in tree.body if isinstance(n, ast.Assign) for t in n.targets if isinstance(t, ast.Name)}

    def fields(self, cls: str) -> dict[str, ast.AnnAssign]:
        """With those of the classes it extends."""
        out: dict[str, ast.AnnAssign] = {}
        for base in self.classes[cls].bases:
            if isinstance(base, ast.Name) and base.id in self.classes:
                out |= self.fields(base.id)
        return out | {n.target.id: n for n in self.classes[cls].body if isinstance(n, ast.AnnAssign) and isinstance(n.target, ast.Name)}

    def kind(self, t: ast.expr) -> str:
        match t:
            case ast.Name(id=name) if name in self.names:
                return self.kind(self.names[name])
            case ast.Name(id=name):
                return PLAIN.get(name, name)
            case ast.BinOp(left=left):  # `X | None`: the default says that it may be empty
                return self.kind(left)
            case ast.Subscript(value=ast.Name(id="Literal"), slice=choice):
                return " or ".join(f"`{x.value}`" for x in (choice.elts if isinstance(choice, ast.Tuple) else [choice]) if isinstance(x, ast.Constant))
            case ast.Subscript(value=ast.Name(id="list"), slice=of):
                return f"list of {self.kind(of)}"
            case ast.Subscript(value=ast.Name(id="dict"), slice=ast.Tuple(elts=[_, of])):
                return f"map of {self.kind(of)}"
        return ast.unparse(t)

    def inside(self, t: ast.expr) -> tuple[str, str] | None:
        """The model a field holds, and how one of its entries is written."""
        match t:
            case ast.Name(id=name) if name in self.classes:
                return name, ""
            case ast.Subscript(value=ast.Name(id="list"), slice=ast.Name(id=name)) if name in self.classes:
                return name, "[]"
            case ast.Subscript(value=ast.Name(id="dict"), slice=ast.Tuple(elts=[_, ast.Name(id=name)])) if name in self.classes:
                return name, ".<name>"
        return None

    def row(self, path: str, node: ast.AnnAssign) -> str:
        value, options = node.value, dict[str, ast.expr]()
        if isinstance(value, ast.Call) and isinstance(value.func, ast.Name) and value.func.id == "Field":
            options = {k.arg: k.value for k in value.keywords if k.arg}
            value = options.get("default")
        default = "required" if value is None else self.default(value)
        limits = [LIMITS[k].format(ast.unparse(v)) for k, v in options.items() if k in LIMITS]
        kind = ", ".join([self.kind(node.annotation), *limits])
        about = options.get("description")
        meaning = str(about.value) if isinstance(about, ast.Constant) else ""
        cells = [f"`{path}`", kind, default, _outside_code(meaning)]
        return "| " + " | ".join(c.replace("|", "\\|").replace("\n", " ") for c in cells) + " |"

    def default(self, value: ast.expr) -> str:
        if isinstance(value, ast.Call):
            if not value.args:
                return "see below"
            value = value.args[0]  # SecretStr("...")
        if isinstance(value, ast.Name):
            return f"`{value.id}` in the code"
        if isinstance(value, ast.Constant) and value.value in (None, ""):
            return "empty"
        if isinstance(value, ast.Constant) and isinstance(value.value, bool):
            return f"`{str(value.value).lower()}`"
        if isinstance(value, ast.Dict) and value.keys:
            return "see below"
        text = str(value.value) if isinstance(value, ast.Constant) else ast.unparse(value).replace("'", '"')
        return "empty" if text in ("[]", "{}") else f"`{text}`"

    def rows(self, cls: str, prefix: str) -> list[str]:
        out: list[str] = []
        for name, node in self.fields(cls).items():
            if name == "model_config":
                continue
            path, inner = f"{prefix}{name}", self.inside(node.annotation)
            if inner is None or inner[1]:
                out.append(self.row(path, node))
            if inner:
                out += self.rows(inner[0], f"{path}{inner[1]}.")
        return out


def _outside_code(text: str) -> str:
    """Angle brackets would disappear as HTML."""
    return "".join(p if i % 2 else p.replace("<", "&lt;") for i, p in enumerate(re.split(r"(`[^`]*`)", text)))


HEAD = "| Setting | Values | Default | Meaning |\n|---|---|---|---|"


def settings() -> str:
    source, single, out = Source(SETTINGS), list[str](), list[str]()
    for name, node in source.fields("Settings").items():
        if name == "model_config":
            continue
        inner = source.inside(node.annotation)
        if not inner:
            single.append(source.row(name, node))
            continue
        cls, entry = inner
        about = _outside_code(" ".join((ast.get_docstring(source.classes[cls]) or "").split()))
        out.append("\n\n".join(x for x in (f"### {name}", about, "\n".join([HEAD, *source.rows(cls, f"{name}{entry}.")])) if x))
    return "\n\n".join(["\n".join([HEAD, *single]), *out])


def agent() -> str:
    return "\n".join([HEAD.replace("Setting", "Field", 1), *Source(AGENT, SETTINGS).rows("AgentConfig", "")])


def written(text: str) -> str:
    for name, table in (("settings", settings()), ("agent", agent())):
        start, end = f"<!-- {name}: written by docs/tables.py -->", f"<!-- end of {name} -->"
        before, _, rest = text.partition(start)
        text = f"{before}{start}\n\n{table}\n\n{end}{rest.partition(end)[2]}"
    return text


if __name__ == "__main__":
    file = DOCS / "configuration.md"
    old = file.read_text(encoding="utf-8")
    new = written(old)
    if "--check" in sys.argv and new != old:
        sys.exit("docs/configuration.md is not up to date: python docs/tables.py")
    if new != old:
        file.write_text(new, encoding="utf-8")
