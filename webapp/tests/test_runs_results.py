"""Results (milestone 7, the app side): collected once, stored, served in a locked frame and shown
by what the strategy provides."""

import re
from html import unescape
from pathlib import Path

import pytest
from django.core.files.storage import default_storage
from django.core.management import call_command
from django.core.management.base import CommandError

from adapters.base import VERDICTS, Problem, Result
from drivers.base import Status
from github import GitHubUnavailable, NotFound
from runs import results
from runs.models import VERDICT_LABELS, TestRun
from tests.follow_helpers import SHA, make_pull, make_run, scripted, snapshot
from tests.pulls_helpers import body

REPORT = b"<html><body><h1>Report</h1><script>alert(1)</script></body></html>"
EVIL = "<script>alert('x')</script>"


@pytest.fixture
def me(client, gateway, django_user_model):
    user = django_user_model.objects.create(username="someone")
    client.force_login(user)
    return user


@pytest.fixture
def pair():
    with scripted() as both:
        yield both


def text_of(html: str) -> str:
    """The words on a page: tags gone, spaces collapsed (and none left before punctuation)."""
    words = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html))
    return re.sub(r" ([,.])", r"\1", words)


def completed(user, pull=None, **kwargs) -> TestRun:
    values = {"state": "completed", "conclusion": "success", **kwargs}
    return make_run(user, pull, **values)


def stored(user, pull=None, report: bytes | None = REPORT, **kwargs) -> TestRun:
    run = completed(user, pull, results_state="stored", **kwargs)
    if report is not None:
        run.report_key = default_storage.save(results.report_name(run.pk), _content(report))
        run.save(update_fields=["report_key"])
    return run


def _content(data: bytes):
    from django.core.files.base import ContentFile

    return ContentFile(data)


# ---------------------------------------------------------------- collected once


def test_the_first_look_at_a_completed_run_collects_its_result_and_only_once(client, me, pair):
    driver, adapter = pair
    driver.status = Status(state="completed", conclusion="success")
    adapter.result = Result(
        verdict="works",
        summary="It works.",
        comment="A comment.",
        report=REPORT,
        tested=[{"repo": "nightscout/Trio", "sha": SHA}],
    )
    run = make_run(me, state="in_progress")
    client.get(run.path)
    client.get(run.path)
    run.refresh_from_db()
    assert adapter.calls == 1 and driver.count("artifacts") == 1
    assert (run.verdict, run.summary, run.comment) == ("works", "It works.", "A comment.")
    assert run.tested == [{"repo": "nightscout/Trio", "sha": SHA}]
    assert run.results_state == "stored"
    # saved through the storage API, at the documented name
    assert run.report_key == f"reports/{run.pk}/report.html"
    with default_storage.open(run.report_key) as saved:
        assert saved.read() == REPORT
    # syncing again (a poll, a list) does not collect again
    sync_again = client.get(f"/runs/{run.pk}/status.json")
    assert sync_again.json()["done"] is True and adapter.calls == 1


def test_two_syncs_of_a_run_seen_completed_call_the_adapter_once(me, pair):
    from runs.sync import sync_run

    driver, adapter = pair
    driver.status = Status(state="completed", conclusion="success")
    adapter.result = Result(verdict="broken")
    run = make_run(me, state="in_progress")
    sync_run(run)
    sync_run(run)
    assert adapter.calls == 1
    run.refresh_from_db()
    assert run.verdict == "broken"


def test_the_adapter_and_the_source_come_from_the_runs_snapshot(me, pair):
    driver, adapter = pair
    run = completed(me)
    results.collect(run)
    assert adapter.calls == 1 and driver.count("artifacts") == 1


def test_a_stale_object_does_not_collect_a_second_time(me, pair):
    _, adapter = pair
    run = completed(me)
    twin = TestRun.objects.get(pk=run.pk)  # another request holding the same row
    assert results.collect(run) is True
    assert results.collect(twin) is False
    assert adapter.calls == 1
    assert twin.results_state == "stored"  # and it shows what the row holds now


def test_a_run_that_did_not_succeed_has_nothing_to_collect(me, pair):
    _, adapter = pair
    for conclusion in ("failure", "cancelled", "timed_out"):
        run = completed(me, conclusion=conclusion)
        assert results.collect_if_due(run) is False
        assert run.results_state == "pending"
    assert adapter.calls == 0


# ---------------------------------------------------------------- results_state


@pytest.mark.parametrize(
    ("result", "state"),
    [
        (Result(verdict="works", summary="ok", report=REPORT), "stored"),
        (Result(verdict=None, summary="", problems=(Problem("note", "fyi"),)), "stored"),
        (Result(problems=(Problem("missing", "The run left no result.json."),)), "missing"),
        (Result(summary="x", problems=(Problem("missing", "no comment"),)), "stored"),
        (Result(summary="x", problems=(Problem("too_large", "report"),)), "too_large"),
        (Result(problems=(Problem("too_large", "everything"),)), "too_large"),
        (Result(problems=(Problem("invalid", "bad"),)), "stored"),
    ],
)
def test_results_state_follows_what_was_collected(me, pair, result, state):
    _, adapter = pair
    adapter.result = result
    run = completed(me)
    results.collect(run)
    assert run.results_state == state
    assert (run.report_key != "") == bool(result.report)


def test_a_collection_that_raises_is_marked_failed_and_not_retried(me, pair):
    _, adapter = pair
    adapter.error = RuntimeError("boom")
    run = completed(me)
    results.collect(run)
    assert run.results_state == "failed" and run.verdict == ""
    adapter.error = None
    results.collect_if_due(run)
    assert adapter.calls == 1


def test_a_source_that_cannot_be_reached_leaves_the_run_to_be_tried_again(me, pair):
    _, adapter = pair
    adapter.error = GitHubUnavailable("down")
    run = completed(me)
    assert results.collect(run) is False and run.results_state == "pending"
    adapter.error = None
    adapter.result = Result(verdict="works")
    assert results.collect(run) is True and run.results_state == "stored"


def test_files_gone_from_the_source_are_a_missing_result(me, pair):
    _, adapter = pair
    adapter.error = NotFound("the run's artifacts")
    run = completed(me)
    results.collect(run)
    assert run.results_state == "missing"


def test_a_recollected_report_replaces_the_stored_one(me, pair):
    _, adapter = pair
    adapter.result = Result(verdict="works", report=b"<p>one</p>")
    run = completed(me)
    results.collect(run)
    adapter.result = Result(verdict="broken", report=b"<p>two</p>")
    TestRun.objects.filter(pk=run.pk).update(results_state="pending")
    run.refresh_from_db()
    results.collect(run)
    with default_storage.open(run.report_key) as saved:
        assert saved.read() == b"<p>two</p>"
    assert run.report_key == f"reports/{run.pk}/report.html"


def test_collect_results_runs_it_again(me, pair, capsys):
    _, adapter = pair
    adapter.result = Result(verdict="works", report=b"<p>one</p>")
    run = completed(me)
    results.collect(run)
    adapter.result = Result(verdict="partial", gap="x not tested")
    call_command("collect_results", str(run.pk))
    run.refresh_from_db()
    assert run.verdict_line == f"{VERDICT_LABELS['partial'][0]}: x not tested"
    adapter.result = Result(verdict="inconclusive")
    call_command("collect_results", str(run.pk))
    run.refresh_from_db()
    assert run.gap == ""
    assert adapter.calls == 3 and run.verdict == "inconclusive" and run.report_key == ""
    assert "inconclusive" in capsys.readouterr().out
    with pytest.raises(CommandError, match="No run 999"):
        call_command("collect_results", "999")
    TestRun.objects.filter(pk=run.pk).update(conclusion="failure")
    with pytest.raises(CommandError, match="no result to collect"):
        call_command("collect_results", str(run.pk))


# ---------------------------------------------------------------- serving the report


def test_the_report_is_served_in_a_box(client, me):
    run = stored(me)
    response = client.get(f"/runs/{run.pk}/report")
    assert response.status_code == 200 and response.content == REPORT
    assert response["Content-Type"] == "text/html; charset=utf-8"
    assert response["Content-Security-Policy"] == (
        "sandbox; default-src 'none'; img-src data:; style-src 'unsafe-inline'"
    )
    assert response["X-Content-Type-Options"] == "nosniff"
    assert response["Cache-Control"] == "private"
    assert response["X-Frame-Options"] == "SAMEORIGIN"  # this view only: the app frames it
    # everything else still refuses to be framed
    assert client.get(f"/runs/{run.pk}/")["X-Frame-Options"] == "DENY"


def test_a_run_with_no_stored_report_has_a_404(client, me):
    run = stored(me, report=None)
    assert client.get(f"/runs/{run.pk}/report").status_code == 404
    assert client.get("/runs/999/report").status_code == 404
    gone = stored(me, report=b"x")
    default_storage.delete(gone.report_key)
    assert client.get(f"/runs/{gone.pk}/report").status_code == 404


def test_the_report_view_takes_get_only_and_never_a_path(client, me):
    run = stored(me)
    assert client.post(f"/runs/{run.pk}/report").status_code == 405
    TestRun.objects.filter(pk=run.pk).update(report_key="../../etc/passwd")
    assert client.get(f"/runs/{run.pk}/report").status_code == 404


# ---------------------------------------------------------------- the result on the page


def test_a_works_run_shows_the_verdict_the_sections_and_the_locked_frame(client, me):
    run = stored(
        me,
        verdict="works",
        summary="It works.\nSecond line.",
        comment="### Comment\nPost it yourself.",
        tested=[{"repo": "nightscout/Trio", "sha": SHA}],
    )
    html = body(client.get(run.path))
    assert 'class="stamp stamp-works"' in html and ">Finished<" in html
    page = text_of(html)
    assert (
        "Verdict of the testing agent's review pass. Read the summary and the screenshots" in page
    )
    assert "Tested " not in page and "verdict-foot" not in html
    for heading in ("Summary", "Report", "Comment for the pull request"):
        assert f">{heading}</h3>" in html
    # the project allows it, and this person may start its tests: the bot can post it
    assert "Post on the pull request</button>" in html
    assert f'action="/runs/{run.pk}/comment/"' in html
    assert 'data-copy="#comment-source"' in html and ">Copy</button>" in html
    assert "Open in a new tab" in html and f'href="/runs/{run.pk}/report"' in html
    frame = re.search(r"<iframe[^>]*>", html).group(0)
    assert 'sandbox=""' in frame and f'src="/runs/{run.pk}/report"' in frame
    assert "allow-scripts" not in html and "allow-same-origin" not in html
    assert "Test again with these options" in html


# ---------------------------------------------------------------- one summary, folded extras

# Invented text, standing in for what a testing agent writes
SUMMARY = "The settings row shows the last contact time.\nIt moved on after two minutes."
COMMENT = (
    "### Test run\n\n- **Result:** works\n\n"
    + SUMMARY
    + "\n\n| ![Row: &#x27;Last contact&#x27; shown](./a.png)<br><sub>Row: &#x27;Last contact&#x27;"
    " shown &amp; ticking</sub> |"
)


def _between(html: str, start: str, end: str) -> str:
    return html.split(start, 1)[1].split(end, 1)[0]


def test_the_summary_is_shown_once_outside_the_report_and_the_comment(client, me):
    run = stored(me, verdict="works", summary=SUMMARY, comment=COMMENT)
    html = body(client.get(run.path))
    first_line = "The settings row shows the last contact time."
    shown = _between(html, '<div class="verdict-summary">', "</div>")
    assert first_line in shown
    # elsewhere it is only inside the folded comment (as shown, and as copied)
    comment = _between(html, 'aria-labelledby="comment-title">', "</section>")
    shown_folded = _between(comment, '<details class="fold">', "</details>")
    template = _between(comment, '<template id="comment-source">', "</template>")
    assert shown_folded.count(first_line) == 1 and template.count(first_line) == 1
    assert html.count(first_line) == 3
    assert "<iframe" in _between(html, '<section class="fold-wrap fold-link"', "</section>")


def test_the_report_and_the_comment_are_folded_and_the_report_stays_sandboxed(client, me):
    run = stored(me, verdict="works", summary=SUMMARY, comment=COMMENT)
    html = body(client.get(run.path))
    folds = re.findall(r"<details[^>]*>\s*<summary class=\"fold-head\">", html)
    assert folds and all(" open" not in fold.split("<summary")[0] for fold in folds)
    assert len(folds) == 2  # the report and the comment, both closed while there is a summary
    frame = re.search(r"<iframe[^>]*>", html).group(0)
    assert 'sandbox=""' in frame and "allow-" not in html
    # without a summary the report is the result: it is open
    alone = stored(me, verdict="works", summary="", comment="")
    assert '<details class="fold" open>' in body(client.get(alone.path))


def test_the_comment_is_folded_and_copy_takes_its_full_text_as_written(client, me):
    run = stored(me, verdict="works", summary=SUMMARY, comment=COMMENT)
    html = body(client.get(run.path))
    assert 'data-copy="#comment-source"' in html and 'data-copy-shown="#comment-text"' in html
    start = '<section class="fold-wrap" id="comment" aria-labelledby="comment-title">'
    folded = _between(html, start, "</section>")
    assert '<details class="fold">' in folded  # closed
    template = _between(html, '<template id="comment-source">', "</template>")
    # the whole comment, exactly as the strategy wrote it, once the page's own escaping is undone
    from html import unescape

    assert unescape(template) == COMMENT


def test_character_references_in_the_comment_show_as_the_characters(client, me):
    run = stored(me, verdict="works", summary=SUMMARY, comment=COMMENT)
    html = body(client.get(run.path))
    shown = _between(html, '<pre class="comment-text" id="comment-text">', "</pre>")
    assert "&amp;#x27;" not in shown and "&amp;amp;" not in shown
    assert "Row: &#x27;Last contact&#x27; shown &amp; ticking" in shown  # an apostrophe, an &
    assert "&lt;sub&gt;" in shown  # markup in the markdown is still text


def test_a_comment_whose_references_spell_markup_stays_text(client, me):
    run = stored(me, verdict="works", comment="Before &lt;script&gt;alert(1)&lt;/script&gt; after")
    html = body(client.get(run.path))
    assert "<script>alert(1)" not in html
    shown = _between(html, '<pre class="comment-text" id="comment-text">', "</pre>")
    assert shown == "Before &lt;script&gt;alert(1)&lt;/script&gt; after"


def test_the_verdict_caveat_stays_beside_the_verdict(client, me):
    for verdict in VERDICTS:
        run = stored(me, verdict=verdict, summary=SUMMARY)
        html = body(client.get(run.path))
        head = _between(html, '<div class="verdict-head">', "</div>")
        assert f"stamp-{verdict}" in head
        assert (
            "Verdict of the testing agent's review pass. Read the summary and the screenshots"
            " before relying on it." in head
        )


def test_what_was_not_checked_is_said_beside_the_verdict(client, me):
    run = stored(me, verdict="partial", gap="<b>profile</b> switching not tested")
    head = _between(body(client.get(run.path)), '<div class="verdict-head">', "</div>")
    label = VERDICT_LABELS["partial"][0]
    assert f">{label}</span>" in head
    assert '<p class="verdict-gap">&lt;b&gt;profile&lt;/b&gt; switching not tested</p>' in head
    assert 'title="&lt;b&gt;profile&lt;/b&gt; switching not tested"' in body(client.get("/runs/"))


@pytest.mark.parametrize("mode", ["live-read", "real-sign-in", "offline", ""])
def test_only_a_run_the_stand_in_played_is_marked_as_fake(client, me, mode):
    # the strategy's own driver ran it: a real run, wherever it was started from
    real = stored(me, verdict="works", summary=SUMMARY, local_mode=mode)
    assert real.driver_used == real.snapshot["driver"]
    html = body(client.get(real.path))
    assert "Fake run." not in html and "stand-in" not in html and "local mode" not in html
    # another driver played it in the strategy's place
    played = stored(me, verdict="works", summary=SUMMARY, local_mode=mode, driver_used="other")
    html = body(client.get(played.path))
    assert '<p class="banner warn caution" role="note"><strong>Fake run.</strong>' in html
    assert html.index("Fake run.") < html.index("stamp-works")  # read before the verdict


def test_a_report_a_strategy_never_stored_is_not_framed(client, me):
    run = stored(me, report=None, verdict="works", summary="s")
    html = body(client.get(run.path))
    assert "<iframe" not in html and "Open in a new tab" not in html


def test_the_state_and_the_verdict_are_separate_things_on_the_page(client, me):
    run = stored(me, verdict="broken", summary="It does not.")
    html = body(client.get(run.path))
    assert "stamp-broken" in html and "state state-completed state-success" in html
    assert html.index("state-completed") < html.index("stamp-broken")  # the state beside the title


def test_untrusted_text_is_never_markup(client, me):
    run = stored(
        me,
        verdict="works",
        summary=f"Summary {EVIL}",
        comment=f"Comment {EVIL}",
        steps=[
            {"name": f"Step {EVIL}", "state": "completed", "conclusion": "success", "seconds": 3}
        ],
        title=f"Title {EVIL}",
        instructions=f"Instructions {EVIL}",
        options=[{"label": f"Label {EVIL}", "value_label": f"Value {EVIL}"}],
    )
    html = body(client.get(run.path))
    assert "<script>alert" not in html
    assert html.count("&lt;script&gt;alert(&#x27;x&#x27;)&lt;/script&gt;") >= 5
    template = Path(__file__).resolve().parent.parent / "templates" / "runs" / "_result.html"
    assert "|safe" not in template.read_text()


@pytest.mark.parametrize(
    ("tested", "expect"),
    [
        ([{"repo": "nightscout/Trio", "sha": SHA[:10]}], None),
        ([{"repo": "nightscout/Trio", "sha": SHA}], None),
        (
            [{"repo": "nightscout/Trio", "sha": "9d3c0aa" + "0" * 33}],
            "Tested 9d3c0aa, which is newer than 9a1c0e5, the commit this test was started on. "
            "Read the newer commits on GitHub before trusting the verdict.",
        ),
        (
            [
                {"repo": "other/repo", "sha": "9d3c0aa" + "0" * 33},
                {"repo": "nightscout/trio", "sha": SHA[:12]},
            ],
            None,
        ),
    ],
)
def test_the_tested_commit_is_compared_with_the_one_asked_for(client, me, tested, expect):
    run = stored(me, verdict="works", tested=tested)
    html = body(client.get(run.path))
    page = text_of(html)
    if expect:
        assert expect in page
    else:
        # the same commit as the one asked for: no line and no empty strip under the card
        assert "Tested " not in page and "the commit this test was started on" not in page
        assert "verdict-foot" not in html and "which is newer" not in page


def test_a_result_that_names_no_commit_for_this_repository_says_nothing_of_one(client, me):
    run = stored(me, verdict="works", tested=[{"repo": "other/repo", "sha": SHA}])
    page = text_of(body(client.get(run.path)))
    assert "Tested " not in page and "which is newer" not in page


def test_a_section_needs_both_the_strategy_to_provide_it_and_the_result_to_have_it(client, me):
    run = stored(
        me,
        verdict="works",
        summary="A summary",
        comment="A comment",
        strategy_snapshot=snapshot(provides=["report", "verdict"]),
    )
    html = body(client.get(run.path))
    assert "A summary" not in html and "A comment" not in html  # not provided
    assert "<iframe" in html
    empty = stored(me, verdict="works", strategy_snapshot=snapshot(provides=["verdict", "summary"]))
    html = body(client.get(empty.path))
    assert "summary-title" not in html and "<iframe" not in html  # provided, not there


def test_no_verdict_where_one_is_provided_and_none_came(client, me):
    run = stored(me, verdict="", summary="The review step stopped.")
    html = body(client.get(run.path))
    assert "stamp-none" in html
    assert "No verdict. The review step did not produce one." in html
    assert "The review step stopped." in html


def test_a_strategy_that_gives_no_verdicts_says_so(client, me):
    run = stored(
        me,
        strategy_snapshot=snapshot(provides=["report", "summary"]),
        summary="Report only.",
    )
    html = body(client.get(run.path))
    assert "This strategy produces a report, not a verdict." in html
    assert "stamp" not in html and "<iframe" in html


def test_a_result_that_expired_says_so(client, me):
    run = completed(me, results_state="missing")
    html = text_of(body(client.get(run.path)))
    assert "The report for this run is no longer available. Test again." in html
    assert "stamp" not in body(client.get(run.path)) and "<iframe" not in body(client.get(run.path))
    assert "Test again with these options" in html


def test_a_report_too_large_says_so_and_links_the_log(client, me):
    run = completed(
        me,
        results_state="too_large",
        summary="Still readable.",
        external_url="https://github.com/example-org/runner/actions/runs/900",
    )
    html = body(client.get(run.path))
    assert "The report was too large to copy here." in html
    assert 'href="https://github.com/example-org/runner/actions/runs/900"' in html
    assert "Still readable." in html and "<iframe" not in html


def test_a_result_that_could_not_be_read_says_so(client, me):
    run = completed(me, results_state="failed")
    assert "The result of this run could not be read." in body(client.get(run.path))


def test_a_result_not_yet_collected_says_so(client, me, pair):
    _, adapter = pair
    adapter.error = GitHubUnavailable("down")
    run = completed(me)
    assert "The result has not been collected yet." in body(client.get(run.path))


def test_a_failed_run_says_what_stopped_it_in_place_of_the_result(client, me):
    run = completed(
        me,
        conclusion="failure",
        steps=[
            {"name": "Validate", "state": "completed", "conclusion": "success", "seconds": 3},
            {"name": "Build <it>", "state": "completed", "conclusion": "failure", "seconds": 9},
        ],
        external_url="https://github.com/example-org/runner/actions/runs/900",
        verdict="works",  # never shown for a run that did not finish
    )
    html = body(client.get(run.path))
    assert "The run failed at the step &quot;Build &lt;it&gt;&quot;. There is no verdict." in html
    assert 'href="https://github.com/example-org/runner/actions/runs/900"' in html
    assert "stamp" not in html and "Summary" not in html and "<iframe" not in html
    assert ">Failed<" in html


def test_a_cancelled_run_says_who_stopped_it(client, me):
    run = completed(me, conclusion="cancelled", cancelled_by_login="someone")
    page = text_of(body(client.get(run.path)))
    assert "Cancelled by someone." in page and "no result" in page
    assert "Test again with these options" in page


def test_a_timed_out_run_says_so(client, me):
    run = completed(me, conclusion="timed_out")
    assert "The run timed out." in body(client.get(run.path))


# ---------------------------------------------------------------- test again


def test_test_again_goes_to_the_pull_request_with_the_run_named(client, me):
    run = stored(me, verdict="works")
    html = body(client.get(run.path))
    assert (
        'href="/pr/nightscout/Trio/9001/testing/new/?project=trio&amp;strategy=simulator'
        f'&amp;runner=actions&amp;rerun={run.pk}"' in html
    )


def test_the_pull_request_page_fills_the_form_from_the_run(client, me):
    run = stored(
        me,
        verdict="works",
        field_values={
            "agent_instructions": "Look at the lock screen.",
            "agent_minutes": "45",
            "claude_model": "opus",
        },
    )
    html = body(client.get(f"/pr/nightscout/Trio/9001/testing/new/?project=trio&rerun={run.pk}"))
    assert f"Options filled in from run #{run.pk}" in html
    assert '<div class="test-page stack">' in html  # the strategy's own page
    assert "\nLook at the lock screen.</textarea>" in html
    assert re.search(r'value="45"[^>]*checked|checked[^>]*value="45"', html)
    # the run is from before full model IDs and thinking levels: its alias is read as the model
    # that replaced it, and the field it never had shows its default
    assert re.search(r'name="f_claude_model" value="claude-opus-5-6"[^>]* checked', html)
    assert not re.search(r'value="claude-sonnet-5-6"[^>]* checked', html)
    assert 'value="opus"' not in html and 'value="sonnet"' not in html
    assert re.search(r'name="f_claude_effort" value="default"[^>]* checked', html)
    assert "Review and start" in html  # it is only a form: nothing started
    assert TestRun.objects.count() == 1


def test_a_rerun_of_another_pull_requests_run_fills_nothing(client, me):
    other = stored(
        me, make_pull(number=9170), field_values={"agent_instructions": "Somewhere else."}
    )
    form = "/pr/nightscout/Trio/9001/testing/new/?project=trio&strategy=simulator"
    html = body(client.get(f"{form}&rerun={other.pk}"))
    assert "Somewhere else." not in html and "Options filled in" not in html
    assert client.get(f"{form}&rerun=abc").status_code == 200
    # a run that is not there names no test: the tab lists them
    missing = client.get("/pr/nightscout/Trio/9001/testing/new/?rerun=99999")
    assert missing.status_code == 302 and missing["Location"] == "/pr/nightscout/Trio/9001/testing/"
    # the Overview and the tab send the old addresses on to the strategy's form
    old = client.get(f"/pr/nightscout/Trio/9001/?project=trio&rerun={other.pk}")
    assert old.status_code == 302
    assert old["Location"] == f"/pr/nightscout/Trio/9001/testing/new/?project=trio&rerun={other.pk}"
    old = client.get(f"/pr/nightscout/Trio/9001/testing/?project=trio&rerun={other.pk}")
    assert old["Location"] == f"/pr/nightscout/Trio/9001/testing/new/?project=trio&rerun={other.pk}"


def test_test_again_for_a_run_whose_boolean_was_off_leaves_it_off(client, me, use_registry):
    from tests.pulls_helpers import FORKS_ON

    use_registry(
        FORKS_ON
        + """
[[projects.trio.strategies.simulator.fields]]
input = "verbose"
label = "Verbose"
type = "bool"
default = true
"""
    )
    run = stored(me, field_values={"verbose": False})
    html = body(client.get(f"/pr/nightscout/Trio/9001/testing/new/?project=trio&rerun={run.pk}"))
    box = re.search(r'<input type="checkbox" name="f_verbose"[^>]*>', html).group(0)
    assert "checked" not in box


def test_the_heading_is_plain_text_and_the_back_link_names_the_pull_request(client, me):
    pull = make_pull("example-org/Widget", 77, title="Show the widget count")
    for run in (stored(me, pull, verdict="works"), make_run(me, pull, state="in_progress")):
        html = body(client.get(run.path))
        heading = re.search(r"<h1[^>]*>.*?</h1>", html, re.S).group(0)
        assert "<a " not in heading
        assert text_of(heading).strip() == f"{run.label} of example-org/Widget #77"
        assert '<span class="muted mono">#77</span>' in heading
        back = re.search(r'<p class="muted run-back">(.*?)</p>', html, re.S).group(1)
        link = re.fullmatch(r'<a href="(/pr/example-org/Widget/77/[^"]*)">(.*)</a>', back, re.S)
        assert link, back
        assert (
            unescape(text_of(link.group(2))).strip()
            == "← example-org/Widget #77 · Show the widget count"
        )
        assert (
            'href="https://github.com/example-org/Widget/pull/77" target="_blank" '
            'rel="noopener noreferrer">Pull request on GitHub ↗</a>' in html
        )


def test_the_back_link_leaves_out_a_title_the_pull_request_does_not_have(client, me):
    run = stored(me, make_pull("example-org/Widget", 79, title=""), verdict="works")
    back = re.search(r'<p class="muted run-back">(.*?)</p>', body(client.get(run.path)), re.S)
    assert unescape(text_of(back.group(1))).strip() == "← example-org/Widget #79"


def test_the_pull_request_links_follow_the_repository_when_it_is_renamed(client, me):
    pull = make_pull("example-org/Widget", 78)
    run = stored(me, pull, verdict="works")
    pull.repository.full_name = "example-org/Gadget"
    pull.repository.save()
    html = body(client.get(run.path))
    heading = re.search(r"<h1[^>]*>.*?</h1>", html, re.S).group(0)
    assert text_of(heading).strip() == f"{run.label} of example-org/Gadget #78"
    assert 'href="/pr/example-org/Gadget/78/' in html
    assert 'href="https://github.com/example-org/Gadget/pull/78"' in html
    assert "Widget" not in html
