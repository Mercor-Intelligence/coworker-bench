"""No class in the package defines the same method twice."""

from __future__ import annotations

import ast
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src"


def _repeats_on_purpose(decorator: ast.expr) -> bool:
    if isinstance(decorator, ast.Attribute):
        return decorator.attr in ("setter", "deleter", "overload")
    return isinstance(decorator, ast.Name) and decorator.id == "overload"


def _methods_defined_twice(path: Path, root: Path = SRC) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found = []
    for cls in (n for n in ast.walk(tree) if isinstance(n, ast.ClassDef)):
        seen: set[str] = set()
        for node in cls.body:
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            # a property's setter or deleter, or an overload, repeats the name on purpose
            if any(_repeats_on_purpose(d) for d in node.decorator_list):
                continue
            if node.name in seen:
                found.append(f"{path.relative_to(root)}: {cls.name}.{node.name}")
            seen.add(node.name)
    return found


def test_no_class_defines_a_method_twice():
    twice = [hit for path in sorted(SRC.rglob("*.py")) for hit in _methods_defined_twice(path)]
    assert twice == []


def test_a_decorated_repeat_is_still_caught(tmp_path):
    """A decorator written as `a.b` must not let a repeat through, so a second `@functools.cache` method of the
    same name is caught. A property's setter may still repeat the name.
    """
    path = tmp_path / "_probe_twice.py"
    path.write_text(
        "import functools\n"
        "class A:\n"
        "    @property\n    def x(self): return 1\n"
        "    @x.setter\n    def x(self, v): pass\n"
        "    @functools.cache\n    def y(self): return 1\n"
        "    @functools.cache\n    def y(self): return 2\n",
        encoding="utf-8",
    )
    assert _methods_defined_twice(path, root=tmp_path) == ["_probe_twice.py: A.y"]
