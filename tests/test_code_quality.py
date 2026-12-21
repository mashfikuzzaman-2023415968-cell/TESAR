"""Code hygiene that linters do not enforce here (spec Phase 14 item 7).

Over everything that ships (``mdc/``, ``scripts/``, ``experiments/``): every
module, class and public function has a docstring, every public function is
fully typed, and unfinished-work markers are not left in the code (they belong
in PROGRESS.md, "Future work").
"""

from __future__ import annotations

import ast
import re
from collections.abc import Iterator
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
PACKAGES = ("mdc", "scripts", "experiments")
MARKER_RE = re.compile(r"#.*\b(TODO|FIXME|XXX|HACK)\b(?!/)")
Function = ast.FunctionDef | ast.AsyncFunctionDef


def shipped_sources() -> list[Path]:
    """Every Python file outside the tests."""
    return sorted(p for name in PACKAGES for p in (REPO / name).rglob("*.py"))


def where(path: Path, line: int, what: str) -> str:
    return f"{path.relative_to(REPO)}:{line} {what}"


def public_functions(node: ast.AST) -> Iterator[Function]:
    """Public functions and methods; functions nested inside functions are details."""
    for child in ast.iter_child_nodes(node):
        if isinstance(child, ast.ClassDef) and not child.name.startswith("_"):
            yield from public_functions(child)
        elif isinstance(child, Function) and not child.name.startswith("_"):
            yield child


def untyped(func: Function) -> list[str]:
    """Names of parameters without a type, plus ``return`` if that is missing."""
    a = func.args
    params = [*a.posonlyargs, *a.args, *a.kwonlyargs, *filter(None, (a.vararg, a.kwarg))]
    missing = [p.arg for p in params if p.annotation is None and p.arg not in ("self", "cls")]
    return missing + (["return"] if func.returns is None else [])


def test_every_module_and_class_has_a_docstring() -> None:
    sources = shipped_sources()
    assert len(sources) > 50  # the scan really found the code
    missing = []
    for path in sources:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        if not ast.get_docstring(tree):
            missing.append(where(path, 1, "module"))
        missing += [
            where(path, n.lineno, n.name)
            for n in ast.walk(tree)
            if isinstance(n, ast.ClassDef) and not ast.get_docstring(n)
        ]
    assert missing == []


def test_every_public_function_has_a_docstring_and_type_hints() -> None:
    problems = []
    for path in shipped_sources():
        for func in public_functions(ast.parse(path.read_text(encoding="utf-8"))):
            if not ast.get_docstring(func):
                problems.append(where(path, func.lineno, f"{func.name}: no docstring"))
            if names := untyped(func):
                problems.append(where(path, func.lineno, f"{func.name}: untyped {names}"))
    assert problems == []


def test_no_unfinished_work_markers() -> None:
    found = [
        where(path, number, line.strip())
        for path in shipped_sources()
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        if MARKER_RE.search(line) and "no TODO/FIXME markers" not in line
    ]
    assert found == []


def test_the_scan_itself_finds_what_it_should() -> None:
    tree = ast.parse("def f(a, *b, c: int = 1): ...\nclass K:\n    def m(self) -> None: ...\n")
    funcs = list(public_functions(tree))
    assert [f.name for f in funcs] == ["f", "m"]
    assert untyped(funcs[0]) == ["a", "b", "return"]
    assert untyped(funcs[1]) == []
    assert MARKER_RE.search("x = 1  # TODO later") and not MARKER_RE.search("todo = 1")
