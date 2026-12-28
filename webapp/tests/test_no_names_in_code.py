"""Acceptance test 8: the code names no project. Those words belong in config/projects.toml,
adapters/trio_harness.py, docs and tests, and nowhere else."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DIRECTORIES = (
    "osaid_review",
    "accounts",
    "github",
    "pulls",
    "hometabs",
    "runs",
    "registry",
    "drivers",
    "autofill",
    "publicruns",
    "templates",
)
FORBIDDEN = re.compile("trio|loop|nocturne|harness", re.IGNORECASE)
SUFFIXES = {".py", ".html", ".txt", ".css", ".js", ".toml"}


def test_no_project_is_named_in_the_code():
    hits = []
    scanned = 0
    for name in DIRECTORIES:
        folder = ROOT / name
        if not folder.is_dir():
            continue
        for path in sorted(folder.rglob("*")):
            if not path.is_file() or path.suffix not in SUFFIXES or "__pycache__" in path.parts:
                continue
            scanned += 1
            for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                if FORBIDDEN.search(line):
                    hits.append(f"{path.relative_to(ROOT)}:{number}: {line.strip()}")
    assert scanned > 20, "the scan found almost nothing: is the layout what it expects?"
    assert not hits, "a project is named in code:\n" + "\n".join(hits)
