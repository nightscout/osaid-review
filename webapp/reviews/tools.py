"""Where agentic review finds its static tools: REVIEW_TOOLS_DIR's bin/ first (what
deploy/tools/install.py installs, at pinned versions: /opt/review-tools in the image, .tools/ at the
repository's top locally; Semgrep there is a link into its own virtualenv), then PATH. The kit's
lintgate looks for its linters on PATH, so the tools run with bin/ put ahead of it (search_path):
swiftlint comes from bin/ on Linux, git and the other linters from PATH.
"""

import os
import shutil
from pathlib import Path

from django.conf import settings

# what install.py provides; a review says "not run" for any of them that is missing
INSTALLED = ("semgrep", "trufflehog", "trivy")


def folder() -> Path:
    return Path(settings.REVIEW_TOOLS_DIR)


def find(name: str) -> str | None:
    """The tool's full path, or None."""
    own = folder() / "bin" / name
    if own.is_file() and own.exists():
        return str(own)
    return shutil.which(name)


def search_path(path: str) -> str:
    """PATH with bin/ ahead of it, for a tool that looks for others by name (the kit's lintgate)."""
    return os.pathsep.join([str(folder() / "bin"), *([path] if path else [])])


def trivy_cache() -> Path:
    return Path(settings.REVIEW_TRIVY_CACHE_DIR or folder() / "trivy-cache")


def missing() -> list[str]:
    """What a review needs and this server lacks: the tools, git, and Trivy's database."""
    lacking = [name for name in (*INSTALLED, "git") if find(name) is None]
    if not (trivy_cache() / "db" / "trivy.db").is_file():
        lacking.append("Trivy's vulnerability database")
    return lacking
