"""A stand-in for the GitHub CLI, for tests of github.personal and what uses it."""

import subprocess

from github import personal


class FakeGh:
    """Stands in for `gh`: answers `gh auth token` from a list, one answer per call. An answer
    is (exit code, output) or an exception to raise."""

    def __init__(self, monkeypatch, *answers):
        self.answers = list(answers)
        self.calls = []
        monkeypatch.setattr(personal.shutil, "which", lambda name: f"/opt/bin/{name}")
        monkeypatch.setattr(personal.subprocess, "run", self.run)

    def run(self, command, **kwargs):
        self.calls.append(command)
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        code, out = answer
        return subprocess.CompletedProcess(command, code, stdout=out, stderr="")


class Clock:
    """The monotonic clock github.personal keeps the CLI's token by: move it with `now`."""

    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now
