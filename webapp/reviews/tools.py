"""Where agentic review finds its static tools: REVIEW_TOOLS_DIR's bin/ first (what
deploy/tools/install.py installs, at pinned versions: /opt/review-tools in the image, .tools/ at the
repository's top locally; Semgrep there is a link into its own virtualenv), then PATH. git and the
linters lintgate runs come from PATH.
"""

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


def trivy_cache() -> Path:
    return Path(settings.REVIEW_TRIVY_CACHE_DIR or folder() / "trivy-cache")


def missing() -> list[str]:
    """What a review needs and this server lacks: the tools, git, and Trivy's database."""
    lacking = [name for name in (*INSTALLED, "git") if find(name) is None]
    if not (trivy_cache() / "db" / "trivy.db").is_file():
        lacking.append("Trivy's vulnerability database")
    return lacking
