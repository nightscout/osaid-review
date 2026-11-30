"""Shared pieces of the autofill tests (not collected as tests)."""

import io
import json
import tarfile
from pathlib import Path

from django.contrib.auth import get_user_model

from autofill.models import QUEUED, Autofill
from tests.follow_helpers import make_pull

STREAM = Path(__file__).resolve().parent / "fixtures" / "claude-stream.jsonl"
TANDEM = "jwoglom/TandemKit"
TANDEM_HEAD = "4d2e8f6a0c1b3957e8d7c6b5a4f3e2d1c0b9a8f7"  # jwoglom/TandemKit#9004 in the fixtures


def stream_events() -> list[dict]:
    return [json.loads(line) for line in STREAM.read_text().splitlines() if line.startswith("{")]


def recorded_answer() -> dict:
    return stream_events()[-1]["structured_output"]


def person(login: str = "example-dev"):
    return get_user_model().objects.get_or_create(username=login)[0]


def make_autofill(
    *,
    login: str = "example-dev",
    repo: str = TANDEM,
    number: int = 9004,
    head_sha: str = TANDEM_HEAD,
    role: str = "other",
    backend: str = "fake",
    status: str = QUEUED,
    **fields,
) -> Autofill:
    pull = make_pull(repo, number, head_sha=head_sha, title="Settings screen: last contact")
    user = person(login)
    values = {
        "pull": pull,
        "project_key": "trio",
        "strategy_key": "simulator",
        "repo": repo,
        "number": number,
        "head_sha": head_sha,
        "role": role,
        "form_repo": repo,
        "requested_by": user,
        "requested_login": login,
        "status": status,
        "backend": backend,
        "model": "claude-opus-5-5" if backend == "claude" else "stand-in",
        **fields,
    }
    return Autofill.objects.create(**values)


def tarball(files: dict[str, str], top: str = "example-TandemKit-4d2e8f6") -> bytes:
    """A gzipped tarball as GitHub serves one: every file under one top folder."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for name, text in files.items():
            data = text.encode()
            info = tarfile.TarInfo(f"{top}/{name}" if top else name)
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


class FakeClaude:
    """Stands in for the `claude` process: its stdout is a recorded stream. Every one made is
    kept in `made`, with the arguments it was given."""

    made: list["FakeClaude"] = []
    lines: list[str] = []
    exit_code = 0

    def __init__(self, args, **kwargs) -> None:
        self.args = list(args)
        self.kwargs = kwargs
        self.pid = 4242
        self.stdout = io.StringIO("".join(type(self).lines))
        type(self).made.append(self)

    def wait(self, timeout=None) -> int:
        return type(self).exit_code

    @classmethod
    def playing(cls, lines: list[str], exit_code: int = 0):
        cls.made, cls.lines, cls.exit_code = [], lines, exit_code
        return cls
