"""What a review of the head will do (reviews.plan, on the Agentic review tab before there is a
review to show), and the rail's Agentic review card: its state for the head, and the button to
start one or the link to the tab."""

import re
import stat
from pathlib import Path

import pytest

from github.gateway import FileChange, FileList
from pulls.checks import summarise
from reviews import plan, prompt, tools
from reviews.models import AgenticReview
from tasks import runner as tasks
from tests.autofill_helpers import TANDEM, TANDEM_HEAD, person
from tests.follow_helpers import make_pull
from tests.pulls_helpers import body, switch

PR = "/pr/jwoglom/TandemKit/9004/"
TAB = PR + "review/"


@pytest.fixture(autouse=True)
def _quiet(settings, tmp_path, monkeypatch):
    settings.DATA_DIR = tmp_path / "data"
    settings.AUTOFILL_BACKEND = "auto"
    settings.REVIEW_TOOLS_DIR = tmp_path / "tools"
    settings.REVIEW_TRIVY_CACHE_DIR = ""
    monkeypatch.setattr(prompt.StandIn, "step_seconds", 0)
    # only what a test puts in the tools folder is installed
    monkeypatch.setattr(tools.shutil, "which", lambda name, **kw: None)


def _install(*names: str) -> None:
    from django.conf import settings

    for name in names:
        path = Path(settings.REVIEW_TOOLS_DIR) / "bin" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("#!/bin/sh\n")
        path.chmod(path.stat().st_mode | stat.S_IEXEC)


def _trivy_database() -> None:
    database = tools.trivy_cache() / "db" / "trivy.db"
    database.parent.mkdir(parents=True, exist_ok=True)
    database.write_bytes(b"")


def _review(**fields) -> AgenticReview:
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


def _text(html: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html)).replace("&#x27;", "'")


def _plan(html: str) -> str:
    return html.split('id="plan-title"')[1].split("</section>")[0]


def _card(html: str) -> str:
    return html.split('id="agentic-reviews-title"')[1].split("</section>")[0]


def _change(path: str, status: str = "modified") -> FileChange:
    return FileChange(path, "", status, 1, 0, "@@ -1 +1 @@\n-a\n+b\n")


def _by_what(found: list[dict]) -> dict[str, dict]:
    return {c["what"]: c for c in found}


# ---------------------------------------------------------------- the plan, on the tab


def test_the_tab_says_what_a_review_of_this_head_will_do_instead_of_a_general_intro(
    local_client,
):
    html = body(local_client.get(TAB + "?project=trio"))
    assert "An automated review that follows os-aid-review-kit" not in html
    text = _text(_plan(html))
    assert text.startswith(">What a review of this commit will do")
    # the changed files and their tiers
    assert "4 changed files, tiered by the review kit's default preset: 4 medium." in text
    assert "The change reaches the Medium tier" in text
    for name in (
        "TandemPumpManager+Status.swift",
        "LastContactRow.swift",
        "PumpSettingsView.swift",
    ):
        assert name in text
    # the checks, and the tests read from the pull request's own CI as it is now
    for what in ("Lint lintgate", "Secrets trufflehog", "Risky patterns semgrep"):
        assert what in text
    assert "Vulnerabilities trivy" in text and "Tests CI checks" in text
    assert "Now: 1 failed, 1 running, 4 passed." in text
    # offline: the stand-in reads no code, and says so
    assert text.count("Not run here") == 4
    assert "an offline stand-in answers in place of a model" in text
    # what the model looks for, and what comes out
    assert "wrong dose, loosen a safety limit, start or stop automated insulin delivery" in text
    assert "Important Should be fixed before merging." in text
    assert "Nit A minor issue." in text
    assert "Pre-existing A real problem this change did not introduce." in text
    assert "It is advice, not an approval." in text
    # the button is still there, after the plan
    assert html.index('id="plan-title"') < html.index("Run agentic review</button>")


def test_with_a_model_it_names_the_model_and_which_tools_are_missing(local_client, settings):
    settings.AUTOFILL_BACKEND = "claude"
    settings.AUTOFILL_MODEL = "example-model"
    _install("trufflehog", "semgrep", "trivy")  # git, swiftlint and Trivy's database are not
    text = _text(_plan(body(local_client.get(TAB + "?project=trio"))))
    assert "example-model reads the pull request's description" in text
    assert "Lint lintgate New findings only" not in text  # no git: lintgate cannot run
    assert "git is not installed, which the kit's lintgate needs." in text
    assert "Secrets trufflehog Credentials and keys" in text
    assert "Trivy is installed but its vulnerability database is not" in text
    assert text.count("Will run") == 2 and text.count("Not installed here") == 2


def test_a_review_in_progress_shows_its_steps_and_what_it_is_doing(local_client):
    _review(status=tasks.RUNNING, trace=[{"kind": "prep", "text": "Downloading the code"}])
    html = body(local_client.get(TAB))
    assert "Downloading the code" in html
    assert "What this review is doing" in html


def test_a_finished_review_shows_the_review_and_no_plan(local_client):
    _review(status=tasks.SUCCEEDED, record={"tier": "medium", "findings": [], "checks": []})
    html = body(local_client.get(TAB))
    assert 'id="plan-title"' not in html and "rv-verdict" in html


# ---------------------------------------------------------------- the plan, worked out


def test_lint_names_each_language_and_whether_its_linter_is_here(settings):
    _install("git", "ruff")
    changes = [_change("a.py"), _change("b/c.swift"), _change("gone.py", "removed")]
    lint = _by_what(plan.checks(changes, None, reads_code=True))["Lint"]
    assert lint["state"] == plan.READY and lint["result"] == "Will run"
    assert "Runs ruff for Python." in lint["detail"]
    assert (
        "Not installed here: swiftlint for Swift, where the repository has .swiftlint.yml."
        in (lint["detail"])
    )
    nothing = _by_what(plan.checks([_change("README.md")], None, reads_code=True))["Lint"]
    assert nothing["state"] == plan.NOTHING and nothing["result"] == "Nothing to lint"


def test_every_tool_and_the_database_present_means_every_check_will_run():
    _install("git", "ruff", "trufflehog", "semgrep", "trivy")
    _trivy_database()
    found = plan.checks([_change("a.py")], None, reads_code=True)
    assert [c["result"] for c in found] == [
        "Will run",
        "Will run",
        "Will run",
        "Will run",
        "Read, not run",
    ]
    assert found[-1]["detail"].endswith("GitHub's checks could not be read just now.")


def test_the_tests_entry_reports_the_head_checks_as_they_are():
    from github.gateway import CheckRun, CommitChecks

    def run(number, name, conclusion):
        return CheckRun(number, name, "CI", "completed", conclusion, None, None, "", True, 0)

    none = summarise(CommitChecks("a" * 40, (), ()))
    assert plan._ci(none)["detail"].endswith("There are no checks on this commit yet.")
    some = summarise(
        CommitChecks("a" * 40, (run(1, "build", "success"), run(2, "test", "failure")), ())
    )
    assert plan._ci(some)["detail"].endswith("Now: 1 failed, 1 passed.")


def test_exempt_files_are_counted_apart_and_the_model_can_be_off(settings):
    listed = FileList((_change("Trio/Sources/Dose.swift"), _change("docs/chart.png")))
    settings.AUTOFILL_BACKEND = "off"
    shown = plan.build("trio", listed, None)
    assert shown["model"] == {"kind": "off"}
    assert shown["files"]["count"] == 2 and shown["complete"]
    assert sum(c["count"] for c in shown["files"]["counts"]) + len(shown["files"]["exempt"]) == 2
    assert shown["files"]["exempt"] == ["docs/chart.png"]
    assert shown["files"]["split"] == "1 medium and 1 exempt"
    assert plan.build("trio", None, None)["files"] is None


# ---------------------------------------------------------------- the rail's card


def test_the_card_offers_a_review_of_the_head_and_a_link_to_what_it_will_check(local_client):
    card = _card(body(local_client.get(PR + "?project=trio")))
    assert "Agentic review</a>" in card and "Not reviewed yet" in card
    assert f'<form method="post" action="{PR}review/">' in card
    assert 'name="project" value="trio"' in card and "Run agentic review</button>" in card
    assert f'<a href="{PR}review/?project=trio">What it will check</a>' in card
    # the same card on the Agentic tests tab
    assert "Run agentic review</button>" in _card(body(local_client.get(PR + "testing/")))


def test_on_its_own_tab_the_card_leaves_the_button_to_the_page(local_client):
    html = body(local_client.get(TAB + "?project=trio"))
    card = _card(html)
    assert "Not reviewed yet" in card
    assert "<form" not in card and "What it will check" not in card
    assert html.count("Run agentic review</button>") == 1


def test_someone_who_cannot_start_the_projects_tests_gets_the_reason_not_the_button(
    local_client,
):
    switch(local_client, "another-example")  # Loop's: cannot start Trio's tests
    card = _card(body(local_client.get(PR + "?project=trio")))
    assert "<form" not in card
    assert "Agentic review is for people who can start this project&#x27;s tests." in card
    assert "What it will check" in card


def test_the_card_follows_the_review_through_its_states(local_client):
    review = _review(status=tasks.RUNNING, trace=[{"kind": "prep", "text": "Tiered 4 files"}])
    card = _card(body(local_client.get(PR)))
    assert "Reviewing this commit" in card and "Tiered 4 files" not in card
    assert "Tiered 4 files" in body(local_client.get(PR + "review/"))  # the tab has the steps
    assert "<form" not in card and "Follow it on the Agentic review tab" in card

    AgenticReview.objects.filter(pk=review.pk).update(
        status=tasks.FAILED, error="GitHub could not be reached to read the code."
    )
    card = _card(body(local_client.get(PR)))
    assert "The review failed" in card and "GitHub could not be reached" in card
    assert "Run agentic review</button>" in card  # it may be asked for again

    AgenticReview.objects.filter(pk=review.pk).update(
        status=tasks.SUCCEEDED,
        record={"tier": "high", "findings": [{"label": "important", "summary": "x"}]},
    )
    card = _card(body(local_client.get(PR)))
    assert "High tier" in card and "1 important finding" in card
    assert "<form" not in card and "Open the review</a>" in card


def test_a_new_head_shows_the_last_review_of_an_earlier_commit(local_client):
    _review(
        head_sha="e" * 40,
        status=tasks.SUCCEEDED,
        record={"tier": "medium", "findings": [{"label": "nit", "summary": "x"}]},
    )
    card = _card(body(local_client.get(PR)))
    assert "Not reviewed yet" in card
    assert "Last reviewed at" in card and "eeeeeee" in card
    assert "Medium tier, 1 nit." in card
    assert "Run agentic review</button>" in card


def test_the_card_says_when_todays_reviews_are_used_up(local_client, monkeypatch):
    from reviews import offer

    monkeypatch.setattr(offer, "used_up", lambda user: "You have used your 20 agentic reviews.")
    card = _card(body(local_client.get(PR)))
    assert re.search(r'<button type="submit" class="btn btn-s" disabled>', card)
    assert "You have used your 20 agentic reviews." in card
