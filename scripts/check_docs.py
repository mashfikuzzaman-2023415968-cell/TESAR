"""Keep the final documents true (spec G.6 P14).

Usage::

    python scripts/check_docs.py

Three checks, also run by the phase gate and by ``tests/test_docs.py``:

* **References.** In the documents of :data:`CHECKED_DOCS`, a code span such as
  ``path/file.py:10-20`` must name an existing file and existing lines, and
  ``path/file.py:function`` (or ``Class.method``) a definition in that file.
* **Excerpts.** A fenced block right after ``<!-- excerpt path/file.py:10-20 -->``
  must equal those lines (common indentation removed). Line numbers alone would
  stay "valid" after an edit that moves the code; the text would not.
* **Quick start.** :func:`quick_start` reads the commands between the README's
  quick-start markers, so the gate runs exactly what the README tells people to type.
"""

from __future__ import annotations

import ast
import re
import shlex
import sys
import textwrap
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
COMPLIANCE_DOC = "docs/REQUIREMENTS_COMPLIANCE.md"
CHECKED_DOCS = (COMPLIANCE_DOC, "docs/VIVA_NOTES.md")
REQUIREMENTS = ("R1", "R2", "R3", "R4", "R5", "R6")
QUICK_START_BEGIN = "<!-- quick-start:begin -->"
QUICK_START_END = "<!-- quick-start:end -->"

_PATH = r"[\w./-]+\.(?:py|sh|js|html|css|md|yaml|yml|toml|txt|lock)"
FILE_RE = re.compile(rf"`({_PATH})`")
LINES_RE = re.compile(rf"`({_PATH}):(\d+)(?:-(\d+))?`")
SYMBOL_RE = re.compile(rf"`({_PATH}):([A-Za-z_][\w.]*)`")
EXCERPT_RE = re.compile(rf"<!-- excerpt ({_PATH}):(\d+)-(\d+) -->\n```\w*\n(.*?)\n```", re.DOTALL)


class DocsError(ValueError):
    """A document does not have the expected structure."""


def read_lines(root: Path, name: str, first: int, last: int) -> list[str] | None:
    """Lines ``first..last`` (1-based, inclusive) of a repository file, or None if invalid."""
    path = root / name
    if not path.is_file():
        return None
    lines = path.read_text(encoding="utf-8").splitlines()
    return lines[first - 1 : last] if 1 <= first <= last <= len(lines) else None


def defined_names(source: str) -> set[str]:
    """Functions, classes, ``Class.method`` and module-level names defined in ``source``."""
    names: set[str] = set()
    for node in ast.parse(source).body:
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            names.add(node.name)
        if isinstance(node, ast.ClassDef):
            names |= {
                f"{node.name}.{child.name}"
                for child in node.body
                if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef)
            }
        elif isinstance(node, ast.Assign):
            names |= {t.id for t in node.targets if isinstance(t, ast.Name)}
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            names.add(node.target.id)
    return names


def reference_problems(text: str, root: Path = ROOT) -> list[str]:
    """Every file, line range and definition in ``text`` that does not exist."""
    problems = [
        f"{name}: no such file" for name in FILE_RE.findall(text) if not (root / name).is_file()
    ]
    for name, first, last in LINES_RE.findall(text):
        if read_lines(root, name, int(first), int(last or first)) is None:
            problems.append(f"{name}:{first}-{last or first}: no such file or lines")
    for name, symbol in SYMBOL_RE.findall(text):
        path = root / name
        if not path.is_file():
            problems.append(f"{name}:{symbol}: no such file")
        elif symbol not in defined_names(path.read_text(encoding="utf-8")):
            problems.append(f"{name}:{symbol}: not defined there")
    return problems


def excerpt_problems(text: str, root: Path = ROOT) -> list[str]:
    """Every excerpt whose text differs from the lines it cites."""
    problems = []
    if text.count("<!-- excerpt ") != len(EXCERPT_RE.findall(text)):
        problems.append("an excerpt marker is malformed or not followed by a code block")
    for name, first, last, body in EXCERPT_RE.findall(text):
        lines = read_lines(root, name, int(first), int(last))
        if lines is None:
            problems.append(f"excerpt {name}:{first}-{last}: no such file or lines")
        elif textwrap.dedent("\n".join(lines)) != body:
            problems.append(f"excerpt {name}:{first}-{last}: text differs from the file")
    return problems


def compliance_problems(text: str, root: Path = ROOT) -> list[str]:
    """Each requirement needs its own section with an excerpt and a line reference."""
    problems = reference_problems(text, root) + excerpt_problems(text, root)
    sections = re.split(r"^## ", text, flags=re.MULTILINE)
    for req in REQUIREMENTS:
        section = next((s for s in sections if s.startswith(req)), "")
        if not EXCERPT_RE.search(section) or not LINES_RE.search(section):
            problems.append(f"{req}: no section with an excerpt and a line reference")
    return problems


def quick_start(readme: str) -> list[list[str]]:
    """The README's quick-start commands as argument lists, in order."""
    try:
        block = readme.split(QUICK_START_BEGIN, 1)[1].split(QUICK_START_END, 1)[0]
    except IndexError:
        raise DocsError("README.md has no quick-start markers") from None
    code = "\n".join(re.findall(r"```bash\n(.*?)```", block, re.DOTALL))
    commands = [shlex.split(line, comments=True) for line in code.splitlines()]
    commands = [c for c in commands if c]
    if not commands or any(c[0] != "python" for c in commands):
        raise DocsError("the quick start must consist of python commands")
    return commands


def check_all(root: Path = ROOT) -> list[str]:
    """Problems of every checked document and of the README's quick start."""
    problems = []
    for name in CHECKED_DOCS:
        path = root / name
        if not path.is_file():
            problems.append(f"{name}: missing")
            continue
        text = path.read_text(encoding="utf-8")
        check = compliance_problems if name == COMPLIANCE_DOC else reference_problems
        problems += [f"{name}: {p}" for p in check(text, root)]
    try:
        quick_start((root / "README.md").read_text(encoding="utf-8"))
    except DocsError as exc:
        problems.append(str(exc))
    return problems


def main() -> int:
    """CLI entry point: 0 when every document is consistent."""
    problems = check_all()
    for problem in problems:
        print(problem)
    print(f"docs check: {'clean' if not problems else f'{len(problems)} problem(s)'}")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
