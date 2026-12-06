"""The os-aid-review-kit copy the agentic review follows (settings.REVIEW_KIT_DIR, the repository's
os-aid-review-kit/ by default; the image copies the parts read here).

Read from the kit, never from the pull request:

- `kit/review.py`, loaded as a module for its own `tier_of` (the highest tier whose patterns match,
  the gate's files high, exempt files none), its record `render`, and its constants. Loading it
  runs nothing: it is definitions only until `main()`.
- `templates/tiers/<preset>.toml`, the tier presets.
- `templates/.semgrep/`, `templates/trufflehog.yml`, `templates/trivy.yaml`: the rules and
  configuration the kit gives a repository that has none of its own (its ambient mode).
- `templates/assistant-instructions.md`, step 2: how a fresh-context review is done.
"""

import importlib.util
import re
import tomllib
from functools import cache
from pathlib import Path
from types import ModuleType
from typing import Any

from django.conf import settings

TIERS = ("low", "medium", "high")


class KitMissing(Exception):
    """The kit, or a part of it the review needs, is not on this server."""


def root() -> Path:
    return Path(settings.REVIEW_KIT_DIR)


def _need(path: Path) -> Path:
    if not path.exists():
        raise KitMissing(f"the review kit's {path.relative_to(root())} is not on this server")
    return path


@cache
def _load(path: str, name: str = "os_aid_review_kit_review") -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise KitMissing(f"the review kit's {Path(path).name} cannot be loaded")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def module() -> ModuleType:
    """The kit's review.py (definitions only)."""
    return _load(str(_need(root() / "kit" / "review.py")))


def presets() -> list[str]:
    folder = root() / "templates" / "tiers"
    return sorted(p.stem for p in folder.glob("*.toml")) if folder.is_dir() else []


def preset(name: str) -> dict[str, Any]:
    """A tier preset, by name ("trio", "default", ...). An unknown name is the default's."""
    folder = root() / "templates" / "tiers"
    chosen = name if name in presets() else "default"
    with open(_need(folder / f"{chosen}.toml"), "rb") as fh:
        config = tomllib.load(fh)
    config["_preset"] = chosen
    return config


def tier_of(path: str, config: dict[str, Any]) -> tuple[str | None, str]:
    """(tier or None for exempt, why): the kit's own rule."""
    return module().tier_of(path, config)


def highest(tiers: list[str | None]) -> str:
    present = [t for t in tiers if t]
    return max(present, key=TIERS.index) if present else ""


def render(record: dict[str, Any]) -> str:
    """The record as the kit writes one (Markdown with the JSON block)."""
    return module().render(record)


def semgrep_rules() -> Path:
    return _need(root() / "templates" / ".semgrep")


def trufflehog_config() -> Path:
    return _need(root() / "templates" / "trufflehog.yml")


def trivy_config() -> Path:
    return _need(root() / "templates" / "trivy.yaml")


def lintgate() -> Path:
    return _need(root() / "kit" / "lintgate.py")


def lintgate_module() -> ModuleType:
    """The kit's lintgate.py (definitions only), for which linters it runs on which files."""
    return _load(str(lintgate()), "os_aid_review_kit_lintgate")


def review_instructions() -> str:
    """Step 2 of the kit's assistant instructions: how the fresh-context review is done."""
    text = _need(root() / "templates" / "assistant-instructions.md").read_text(encoding="utf-8")
    found = re.search(r"^2\. (.*?)(?=^\d\. )", text, re.S | re.M)
    if found is None:
        raise KitMissing("the review kit's instructions no longer have a review step")
    return " ".join(found.group(1).split())
