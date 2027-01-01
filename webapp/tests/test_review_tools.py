"""Agentic review's surroundings: the static tools (where they are found, that the image provides
them, and that they really run where they are installed), the record's tests entry from the pull
request's own CI, and how the pull request page shows reviews (the tab bar's glyphs, the rail on
the Agentic review tab, the Agentic reviews card on the Overview)."""

import json
import os
import re
import shutil
import stat
from datetime import UTC, datetime
from pathlib import Path

import pytest
from django.conf import settings as django_settings

from github import GitHubUnavailable
from github.gateway import CheckRun, CommitChecks, FileChange, StatusContext
from pulls import tabstates
from reviews import checks, ci, kit, prompt, system_checks, tools
from reviews.models import AgenticReview
from tasks import runner as tasks
from tests.autofill_helpers import TANDEM, TANDEM_HEAD, person
from tests.follow_helpers import make_pull
from tests.pulls_helpers import body

TOP = Path(__file__).resolve().parent.parent.parent
DOCKERFILE = (TOP / "deploy" / "Dockerfile").read_text()
INSTALL = TOP / "deploy" / "tools" / "install.py"
SEMGREP_REQUIREMENTS = TOP / "deploy" / "tools" / "semgrep-requirements.txt"
PR = "/pr/jwoglom/TandemKit/9004/"
WHEN = datetime(2026, 12, 5, 12, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _quiet(settings, tmp_path, monkeypatch):
    settings.DATA_DIR = tmp_path / "data"
    settings.AUTOFILL_BACKEND = "auto"
    settings.REVIEW_TOOLS_DIR = tmp_path / "tools"
    settings.REVIEW_TRIVY_CACHE_DIR = ""
    monkeypatch.setattr(prompt.StandIn, "step_seconds", 0)


# ---------------------------------------------------------------- the tools: found, and provided


def _executable(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\necho 1.0\n")
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    return path


def test_the_tools_folder_comes_before_path_and_semgrep_is_its_own_virtualenv(
    tmp_path, monkeypatch
):
    folder = Path(django_settings.REVIEW_TOOLS_DIR)
    monkeypatch.setattr(tools.shutil, "which", lambda name, **kw: f"/usr/bin/{name}")
    assert tools.find("semgrep") == "/usr/bin/semgrep"  # nothing in the folder yet: PATH
    # what install.py makes: the program in its virtualenv, linked from bin/
    program = _executable(folder / "semgrep" / "bin" / "semgrep")
    (folder / "bin").mkdir(parents=True)
    (folder / "bin" / "semgrep").symlink_to(os.path.relpath(program, folder / "bin"))
    _executable(folder / "bin" / "trufflehog")
    assert tools.find("semgrep") == str(folder / "bin" / "semgrep")
    assert Path(tools.find("semgrep")).resolve() == program.resolve()
    assert tools.find("trufflehog") == str(folder / "bin" / "trufflehog")
    assert tools.trivy_cache() == folder / "trivy-cache"
    # a broken link is no tool
    (folder / "bin" / "trivy").symlink_to(folder / "nowhere")
    assert tools.find("trivy") == "/usr/bin/trivy"


def test_a_missing_tool_is_a_warning_at_start_up(monkeypatch):
    monkeypatch.setattr(tools.shutil, "which", lambda name, **kw: None)
    (warning,) = system_checks.review_tools()
    assert warning.id == "reviews.W001"
    assert "semgrep, trufflehog, trivy, git, Trivy's vulnerability database" in warning.msg
    assert "deploy/tools/install.py" in warning.hint
    folder = Path(django_settings.REVIEW_TOOLS_DIR)
    for name in ("semgrep", "trufflehog", "trivy", "git"):
        _executable(folder / "bin" / name)
    (folder / "trivy-cache" / "db").mkdir(parents=True)
    (folder / "trivy-cache" / "db" / "trivy.db").write_text("")
    assert system_checks.review_tools() == []


def _stage(name: str) -> str:
    """One stage of the Dockerfile, from its FROM to the next."""
    found = re.search(rf"^FROM [^\n]* AS {name}\n(.*?)(?=^FROM |\Z)", DOCKERFILE, re.S | re.M)
    assert found, f"no {name} stage in deploy/Dockerfile"
    return found.group(1)


def test_the_image_provides_every_tool_a_review_runs():
    tools_stage = _stage("tools")
    assert "COPY deploy/tools/install.py deploy/tools/semgrep-requirements.txt" in tools_stage
    assert re.search(r"^RUN python \S*install\.py /opt/review-tools$", tools_stage, re.M)
    runtime = _stage("runtime")
    assert "COPY --from=tools /opt/review-tools /opt/review-tools" in runtime
    assert "REVIEW_TOOLS_DIR=/opt/review-tools" in runtime
    assert re.search(r"apt-get install -y --no-install-recommends git\b", runtime)
    assert "os-aid-review-kit/templates" in runtime  # the rules and configuration they use
    # what install.py installs, at pinned versions, each archive checked against a written SHA-256
    text = INSTALL.read_text()
    for tool in ("trufflehog", "trivy", "swiftlint"):
        for arch in ("amd64", "arm64"):
            found = re.search(
                rf'\("{tool}", "linux", "{arch}"\): \(\s*f?"(https://github\.com/[^"]+)",\s*"([0-9a-f]{{64}})"',
                text,
            )
            assert found, f"{tool} linux {arch} is not pinned with a SHA-256"
    assert 'archive.open("swiftlint-static")' in text  # the binary that needs no Swift toolchain
    assert '"--download-db-only"' in text  # Trivy's database, while the image is built
    assert '"--require-hashes"' in text and '":all:"' in text  # Semgrep: hash-pinned wheels only
    pins = [line for line in SEMGREP_REQUIREMENTS.read_text().splitlines() if "==" in line]
    assert any(line.startswith("semgrep==") for line in pins)
    entries = SEMGREP_REQUIREMENTS.read_text().split("\n\n")[0]
    for entry in re.split(r"\n(?=[a-z])", entries.split("\n", 2)[-1]):
        if "==" in entry:
            assert "--hash=sha256:" in entry, entry.split()[0]


def test_semgrep_does_not_join_the_apps_own_requirements():
    for name in ("requirements.txt", "requirements-dev.txt"):
        assert "\nsemgrep==" not in (TOP / name).read_text()


REAL = Path(django_settings.REPO_DIR) / ".tools"


@pytest.mark.skipif(
    not all((REAL / "bin" / n).exists() for n in ("semgrep", "trufflehog", "trivy")),
    reason="the tools are not installed here (python deploy/tools/install.py)",
)
def test_the_installed_tools_really_run(tmp_path, settings):
    settings.REVIEW_TOOLS_DIR = REAL
    code = tmp_path / "code"
    code.mkdir()
    (code / "a.swift").write_text('let host = "10.1.2.3"\n')
    (code / "creds.env").write_text("API_SECRET=abcdefghijklmnopq\n")
    files = [
        FileChange(p, "", "added", 1, 0, "@@ -0,0 +1 @@\n+x\n") for p in ("a.swift", "creds.env")
    ]
    semgrep = checks.semgrep(tmp_path, code, files)
    assert semgrep["result"] == "fail" and semgrep["found"][0]["path"] == "a.swift", semgrep
    hog = checks.trufflehog(tmp_path, code, files)
    assert hog["result"] == "fail" and "abcdefghijklmnopq" not in json.dumps(hog), hog
    if (REAL / "trivy-cache" / "db" / "trivy.db").is_file():
        trivy = checks.trivy(tmp_path, code, files)
        assert trivy["result"] in ("pass", "fail") and "failed" not in trivy["detail"], trivy


SARIF_NOTHING = '{"version": "2.1.0", "runs": [{"tool": {"driver": {"name": "f"}}, "results": []}]}'


@pytest.mark.skipif(shutil.which("git") is None, reason="git")
def test_lintgate_finds_swiftlint_in_the_tools_folder_not_only_on_path(tmp_path, monkeypatch):
    """The image installs swiftlint in REVIEW_TOOLS_DIR/bin, which is not on the server's PATH; the
    kit's lintgate looks for it by name, so the tools run with that folder ahead of PATH."""
    folder = Path(django_settings.REVIEW_TOOLS_DIR)
    calls = tmp_path / "swiftlint-calls"
    swiftlint = folder / "bin" / "swiftlint"
    swiftlint.parent.mkdir(parents=True)
    swiftlint.write_text(f"#!/bin/sh\necho \"$@\" >> {calls}\necho '{SARIF_NOTHING}'\n")
    swiftlint.chmod(0o755)
    monkeypatch.setenv("PATH", os.path.dirname(shutil.which("git")))  # no swiftlint on PATH
    assert checks.tool_env(tmp_path)["PATH"].split(os.pathsep)[0] == str(folder / "bin")
    code = tmp_path / "code"
    (code / "Sources").mkdir(parents=True)
    (code / "Sources" / "a.swift").write_text("let a = 1\nlet b = 2\n")
    (code / ".swiftlint.yml").write_text("only_rules:\n  - trailing_whitespace\n")
    files = [
        FileChange(
            "Sources/a.swift", "", "modified", 1, 0, "@@ -1 +1,2 @@\n let a = 1\n+let b = 2\n"
        )
    ]
    tiers = tmp_path / "tiers.toml"
    tiers.write_text(prompt.exempt_toml(kit.preset("default")))
    found = checks.lint(tmp_path, code, files, tiers)
    assert found["result"] == "pass" and "not installed" not in found["detail"], found
    ran = calls.read_text()
    assert "lint --quiet --reporter sarif --config .swiftlint.yml" in ran and "a.swift" in ran


@pytest.mark.skipif(
    shutil.which("git") is None or not (REAL / "bin" / "swiftlint").exists(),
    reason="swiftlint is not installed here (python deploy/tools/install.py, on Linux)",
)
def test_the_installed_swiftlint_counts_only_the_findings_a_change_adds(tmp_path, settings):
    settings.REVIEW_TOOLS_DIR = REAL
    # a trailing semicolon already there is not this change's; the trailing whitespace it adds is
    before = "let a = 1;\n"
    after = "let a = 1;\nlet b = 2 \n"
    code = tmp_path / "code"
    (code / "Sources").mkdir(parents=True)
    (code / "Sources" / "a.swift").write_text(after)
    (code / ".swiftlint.yml").write_text(
        "only_rules:\n  - trailing_whitespace\n  - trailing_semicolon\n"
    )
    files = [
        FileChange(
            "Sources/a.swift", "", "modified", 1, 0, "@@ -1 +1,2 @@\n let a = 1;\n+let b = 2 \n"
        )
    ]
    assert checks.reverse_patch(after, files[0].patch) == before
    tiers = tmp_path / "tiers.toml"
    tiers.write_text(prompt.exempt_toml(kit.preset("default")))
    found = checks.lint(tmp_path, code, files, tiers)
    assert found["result"] == "fail", found
    assert [(f["path"], f["line"], f["rule"]) for f in found["found"]] == [
        ("Sources/a.swift", 2, "swiftlint trailing_whitespace")
    ], found


# ---------------------------------------------------------------- the tests entry: the CI


def _run(name, status="completed", conclusion="success", url="https://github.com/o/r/runs/1"):
    return CheckRun(1, name, "CI", status, conclusion, None, None, url, True, 0)


class Gateway:
    def __init__(self, found):
        self.found = found

    def commit_checks(self, repo, sha):
        if isinstance(self.found, Exception):
            raise self.found
        return self.found


def test_the_tests_entry_is_the_pull_requests_ci_at_the_reviewed_head():
    found = CommitChecks(
        "a" * 40,
        (
            _run("build"),
            _run("unit tests", conclusion="failure", url="https://github.com/o/r/runs/2"),
            _run("lint", status="in_progress", conclusion=""),
            _run("docs", conclusion="skipped"),
        ),
        (StatusContext("ci/other", "success", "", "https://ci.example/1", None),),
    )
    entry = ci.entry(Gateway(found), "o/r", "a" * 40, WHEN)
    assert entry["name"] == "tests (CI checks)" and entry["result"] == "failed"
    assert entry["counts"] == {"passed": 2, "failed": 1, "pending": 1, "skipped": 1}
    assert entry["ci"] == [
        {"name": "CI / unit tests", "outcome": "failed", "url": "https://github.com/o/r/runs/2"},
        {"name": "CI / lint", "outcome": "pending", "url": "https://github.com/o/r/runs/1"},
    ]
    assert entry["detail"].startswith("2 passed, 1 failed, 1 pending, 1 skipped at aaaaaaa")
    assert (
        "2026-12-05 12:00 UTC" in entry["detail"] and "failing: CI / unit tests" in entry["detail"]
    )
    md = ci.markdown(entry)
    assert (
        "Nothing was run here" in md
        and "- failed: CI / unit tests https://github.com/o/r/runs/2" in md
    )


@pytest.mark.parametrize(
    ("runs", "result"),
    [
        ((), "none"),
        ((_run("build"),), "passed"),
        ((_run("build"), _run("slow", status="queued", conclusion="")), "pending"),
    ],
)
def test_the_ci_result_in_a_word(runs, result):
    assert (
        ci.entry(Gateway(CommitChecks("b" * 40, runs, ())), "o/r", "b" * 40, WHEN)["result"]
        == result
    )


def test_ci_that_cannot_be_read_is_unknown_not_a_pass():
    entry = ci.entry(Gateway(GitHubUnavailable("down")), "o/r", "c" * 40, WHEN)
    assert entry["result"] == "unknown" and "could not be read" in entry["detail"]


# ---------------------------------------------------------------- the page: tabs, rail, card


def _review(**fields):
    pull = make_pull(TANDEM, 9004, head_sha=TANDEM_HEAD, title="Settings screen: last contact")
    values = {
        "pull": pull,
        "repo": TANDEM,
        "number": 9004,
        "head_sha": TANDEM_HEAD,
        "project_key": "trio",
        "requested_by": person(),
        "requested_login": "example-dev",
        "backend": "fake",
        **fields,
    }
    return AgenticReview.objects.create(**values)


class Run:
    def __init__(self, state="completed", conclusion="success", verdict=""):
        self.state, self.conclusion, self.verdict = state, conclusion, verdict
        self.state_label = state

    @property
    def shows_verdict(self):
        return self.state == "completed" and self.conclusion == "success" and bool(self.verdict)

    @property
    def verdict_display(self):
        return (self.verdict, "")

    @property
    def verdict_line(self):
        return self.verdict


def test_each_result_tab_has_a_glyph_for_its_state():
    class Found:
        def __init__(self, status, important=0):
            self.status, self.important = status, important

    assert tabstates.review_state(None).glyph == "none"
    assert [
        tabstates.review_state(Found(s)).glyph for s in ("skipped", "queued", "running", "failed")
    ] == [
        "none",
        "queued",
        "running",
        "failure",
    ]
    assert tabstates.review_state(Found("succeeded")).glyph == "success"
    assert tabstates.review_state(Found("succeeded", important=2)).glyph == "waiting"
    assert tabstates.tests_state(None).glyph == "none"
    cases = {
        ("queued", "", ""): "queued",
        ("in_progress", "", ""): "running",
        ("start_failed", "", ""): "failure",
        ("completed", "success", "works"): "success",
        ("completed", "success", "partial"): "waiting",
        ("completed", "success", "broken"): "failure",
        ("completed", "success", "inconclusive"): "waiting",
        ("completed", "cancelled", ""): "skipped",
        ("completed", "failure", ""): "failure",
    }
    for (state, conclusion, verdict), glyph in cases.items():
        assert tabstates.tests_state(Run(state, conclusion, verdict)).glyph == glyph, state
    assert tabstates.checks_state(None).glyph == "none"


def _tabs(html: str) -> dict[str, str]:
    """{tab label: its glyph}, for the tabs that have one."""
    nav = html.split('<nav class="pr-tabs"')[1].split("</nav>")[0]
    found = re.findall(r'data-tab-state="([a-z]+)".*?</span></span>([A-Za-z ]+)', nav)
    return {label.strip(): glyph for glyph, label in found}


def test_the_tab_bar_shows_none_yet_then_each_categorys_state(local_client):
    html = body(local_client.get(PR + "?project=trio"))
    states = _tabs(html)
    assert set(states) == {"CI checks", "Agentic review", "Agentic tests"}
    assert states["Agentic review"] == "none" and states["Agentic tests"] == "none"
    assert ".ci-none::before" in (Path(django_settings.BASE_DIR) / "static/css/app.css").read_text()
    _review(status=tasks.SUCCEEDED, record={"tier": "medium", "findings": []})
    assert _tabs(body(local_client.get(PR)))["Agentic review"] == "success"
    AgenticReview.objects.update(
        record={"tier": "high", "findings": [{"label": "important", "summary": "x"}]}
    )
    html = body(local_client.get(PR))
    assert _tabs(html)["Agentic review"] == "waiting"
    assert 'title="1 important finding"' in html


def test_the_review_tab_has_the_same_rail_as_the_other_tabs(local_client):
    html = body(local_client.get(PR + "review/?project=trio"))
    rail = html.split('<aside class="pr-rail')[1].split("</aside>")[0]
    assert 'id="checks-title"' in rail and "CI Checks</a>" in rail
    testing = body(local_client.get(PR + "testing/?project=trio"))
    assert '<aside class="pr-rail' in testing and "CI Checks</a>" in testing


def test_the_overview_has_an_agentic_reviews_card_under_the_reviews(local_client):
    html = body(local_client.get(PR + "?project=trio"))
    rail = html.split('<aside class="pr-rail')[1].split("</aside>")[0]
    card = rail.split('id="agentic-reviews-title"')[1].split("</section>")[0]
    assert "Agentic review</a>" in card and "Not reviewed yet" in card
    assert rail.index("agentic-reviews-title") < rail.index("checks-title")
    if 'id="reviews-title"' in rail:
        assert rail.index("reviews-title") < rail.index("agentic-reviews-title")
    _review(
        status=tasks.SUCCEEDED,
        record={"tier": "high", "findings": [{"label": "nit", "summary": "x"}]},
    )
    card = body(local_client.get(PR)).split('id="agentic-reviews-title"')[1].split("</section>")[0]
    assert "High tier" in card and '<span class="rail-rv-headline">1 nit</span>' in card
    assert card.count("rv-seg is-reached") == 3  # the gauge, full at high
    # the same rail on the Agentic review and Agentic tests tabs
    for tab in ("review/", "testing/"):
        html = body(local_client.get(PR + tab))
        assert 'id="agentic-reviews-title"' in html and 'id="agentic-rail-title"' in html


def test_a_review_records_the_ci_and_gives_it_to_the_model(local_client, monkeypatch):
    from reviews import runner

    monkeypatch.setattr(runner, "spawn", lambda review: runner.run_review(review.pk))
    local_client.get(PR + "review/")
    from tests.pulls_helpers import post

    post(local_client, PR + "review/", project="trio")
    review = AgenticReview.objects.get()
    assert review.status == tasks.SUCCEEDED, review.error
    entry = review.record["checks"][-1]
    assert entry["name"] == "tests (CI checks)"
    assert entry["result"] in ("passed", "failed", "pending", "none")
    assert not any(c["name"] == "tests" for c in review.record["checks"])
    assert "CI checks at the head:" in " ".join(review.recent_steps(20))
    html = body(local_client.get(PR + "review/"))
    assert 'Tests <span class="rv-tool">CI checks</span>' in html


def test_the_tools_are_named_in_the_kits_record_only_by_what_ran(tmp_path, monkeypatch):
    # nothing installed: each is "not run", and the record never says "pass" for it
    monkeypatch.setattr(tools.shutil, "which", lambda name, **kw: None)
    found = checks.run_all(tmp_path, tmp_path, [], tmp_path / "t.toml")
    assert all(c["result"] == "not run" for c in found)
    assert kit.render(
        {
            "id": "x",
            "tier": "low",
            "author": "a",
            "reviewer": "r",
            "created": "c",
            "branch": "b",
            "parent": "p" * 10,
            "files": [],
            "explanation": "e",
            "checks": found,
            "findings": [],
            "human_review": {"status": "pending"},
        }
    )


def test_install_script_refuses_a_download_with_the_wrong_hash(monkeypatch, tmp_path):
    import importlib.util

    spec = importlib.util.spec_from_file_location("review_tools_install", INSTALL)
    install = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(install)

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return b"not the release"

    monkeypatch.setattr(install.urllib.request, "urlopen", lambda *a, **k: Response())
    with pytest.raises(SystemExit, match="not the pinned"):
        install._download("https://example.invalid/x.tar.gz", "0" * 64)
