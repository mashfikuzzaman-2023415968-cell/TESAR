"""The final documents stay true: references, excerpts, README quick start (spec G.6 P14)."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "scripts"))

import check_docs as cd  # noqa: E402

SOURCE = "X = 1\n\n\nclass Box:\n    def open(self):\n        return X\n"
EXCERPT = "<!-- excerpt box.py:{lines} -->\n```python\n{body}\n```\n"


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    """A tiny repository with one source file."""
    (tmp_path / "box.py").write_text(SOURCE)
    return tmp_path


def test_repository_documents_are_consistent() -> None:
    assert cd.check_all() == []


@pytest.mark.parametrize("ref", ["box.py", "box.py:6", "box.py:4-6", "box.py:X", "box.py:Box.open"])
def test_good_references(tree: Path, ref: str) -> None:
    assert cd.reference_problems(f"see `{ref}`", tree) == []


@pytest.mark.parametrize(
    "ref",
    ["gone.py", "gone.py:1", "box.py:7", "box.py:5-4", "box.py:0", "box.py:close", "gone.py:X"],
)
def test_broken_references_are_reported(tree: Path, ref: str) -> None:
    assert len(cd.reference_problems(f"see `{ref}`", tree)) == 1


def test_excerpt_must_equal_the_cited_lines(tree: Path) -> None:
    body = "def open(self):\n    return X"  # common indentation removed
    assert cd.excerpt_problems(EXCERPT.format(lines="5-6", body=body), tree) == []
    # The range still exists after the code moved, but the text gives it away.
    (tree / "box.py").write_text("# new first line\n" + SOURCE)
    assert "text differs" in cd.excerpt_problems(EXCERPT.format(lines="5-6", body=body), tree)[0]
    assert "no such" in cd.excerpt_problems(EXCERPT.format(lines="5-60", body=body), tree)[0]
    assert "malformed" in cd.excerpt_problems("<!-- excerpt box.py:1 -->\ntext", tree)[0]


def test_every_requirement_needs_evidence(tree: Path) -> None:
    section = "## {} Title\n`box.py:1`\n" + EXCERPT.format(lines="1-1", body="X = 1")
    text = "".join(section.replace("{}", r) for r in cd.REQUIREMENTS)
    assert cd.compliance_problems(text, tree) == []
    without = text.replace("## R4 ", "## Something else ")
    assert cd.compliance_problems(without, tree) == [
        "R4: no section with an excerpt and a line reference"
    ]


def test_quick_start_is_read_from_the_readme() -> None:
    commands = cd.quick_start((REPO / "README.md").read_text(encoding="utf-8"))
    assert len(commands) == 3  # images, coordinator, cluster (spec Phase 14 item 1)
    assert [c[1] for c in commands] == [
        "scripts/make_test_images.py",
        "-m",
        "scripts/local_cluster.py",
    ]
    with pytest.raises(cd.DocsError, match="markers"):
        cd.quick_start("# no quick start")
    with pytest.raises(cd.DocsError, match="python commands"):
        cd.quick_start(f"{cd.QUICK_START_BEGIN}\n```bash\nrm -r x\n```\n{cd.QUICK_START_END}")
