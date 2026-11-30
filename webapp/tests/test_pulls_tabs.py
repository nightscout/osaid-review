# ruff: noqa: E501, RUF001  (the expected markup reads better whole; the glyphs are the page's)
"""The Commits, one-commit, Files changed and Checks tabs, against the invented fixtures.

The pull request is jwoglom/TandemKit#9004 (three commits; threads on the code, one of them
resolved; SwiftLint annotations on the head and on the middle commit) and, for the held-back
workflows, nightscout/nocturne#9020. Where a case needs data the fixtures do not hold (an
unsafe link, a file with no patch), `Tweaked` changes what one gateway call answers.
"""

import dataclasses
import re
from dataclasses import replace

import pytest
from django.contrib.auth import get_user_model
from django.utils import timezone

from github import get_gateway
from github.fixtures import simulate_outage
from github.gateway import CommitChecks, FileChange, FileList
from pulls.models import PullRequest
from pulls.render.tree import file_anchor
from tests.follow_helpers import make_run
from tests.pulls_helpers import Spy, body

PR = "/pr/jwoglom/TandemKit/9004/"
FIRST, MIDDLE, HEAD = "a17c3d0", "e02d6b1", "4d2e8f6"
STATUS_FILE = "TandemKit/PumpManager/TandemPumpManager+Status.swift"
ROW_FILE = "TandemKit/Settings/LastContactRow.swift"
SETTINGS_FILE = "TandemKit/Settings/PumpSettingsView.swift"
TESTS_FILE = "TandemKitTests/LastContactRowTests.swift"


class Tweaked:
    """A gateway whose answer to some calls is changed: `name=function(answer, *args)`."""

    def __init__(self, inner, **after):
        self.inner, self.after = inner, after

    def __getattr__(self, name):
        attribute = getattr(self.inner, name)
        if name not in self.after or not callable(attribute):
            return attribute

        def changed(*args, **kwargs):
            return self.after[name](attribute(*args, **kwargs), *args)

        return changed


@pytest.fixture
def tweak(local_client, use_gateway):
    """`tweak(call=function)` changes what the fixture gateway answers to that call."""

    def apply(**after):
        use_gateway(Tweaked(get_gateway(), **after))

    return apply


@pytest.fixture
def spy(local_client, use_gateway):
    return use_gateway(Spy(get_gateway()))


def page(client, path, status=200):
    response = client.get(path)
    assert response.status_code == status, path
    return body(response)


def section(html, path):
    """The markup of one file's section of a Files changed page."""
    start = html.index(f'<details class="file" id="{file_anchor(path)}"')
    return html[start : html.index("</details>\n", html.index("</table>", start))]


def sections(html):
    return re.findall(r'<details class="file" id="(f-[0-9a-f]{12})"', html)


def tree_item(html, path):
    return re.search(rf'<li class="ft-file" data-path="{re.escape(path)}"[^>]*>', html).group(0)


def commits_of_the_pull():
    return get_gateway().pull_commits("jwoglom/TandemKit", 9004)


def full(short):
    """The full sha of the pull request's commit that begins `short`."""
    return next(c.sha for c in commits_of_the_pull() if c.sha.startswith(short))


def linked(short):
    """A commit of the pull request by its short sha, as the pages link it: to its page here, by
    its full sha, which is also the title."""
    sha = full(short)
    return f'<a class="sha mono" href="{PR}commits/{sha}/" title="{sha}">{short}</a>'


# ---------------------------------------------------------------- Commits


def test_commits_are_grouped_by_day_newest_first(local_client):
    html = page(local_client, PR + "commits/")
    found = {c.sha[:7]: c for c in commits_of_the_pull()}
    days = []
    for commit in sorted(found.values(), key=lambda c: c.committed_at, reverse=True):
        local = timezone.localtime(commit.committed_at).date()
        heading = f"Commits on {local.day} {local:%B %Y}"
        if heading not in days:
            days.append(heading)
    assert re.findall(r'<h2 class="day-h"[^>]*>([^<]*)</h2>', html) == days
    titles = re.findall(r'<a class="commit-link" href="[^"]*/commits/([0-9a-f]{7})/">', html)
    assert titles == [HEAD, MIDDLE, FIRST]  # newest first, also within a day
    assert html.count('<span class="tag">head</span>') == 1
    assert (
        f'href="{PR}commits/{HEAD}/">Say “Waiting for pump” before the first status</a> <span'
        in html
    )
    assert "<strong>example-dev</strong> committed 3 days ago" in html
    sha = found[HEAD].sha
    assert f'href="https://github.com/jwoglom/TandemKit/commit/{sha}"' in html
    assert f">{HEAD} ↗</a>" in html


def test_the_head_counts_its_checks_and_older_commits_show_one_glyph(local_client):
    html = page(local_client, PR + "commits/")
    head = html[html.index(f"/commits/{HEAD}/") : html.index(f"/commits/{MIDDLE}/")]
    assert f'<a class="commit-ci" href="{PR}checks/">' in head
    assert re.findall(r'class="ci ci-(\w+)">(\d)<', head) == [
        ("failure", "1"),
        ("running", "1"),
        ("success", "4"),
    ]
    middle = html[html.index(f"/commits/{MIDDLE}/") : html.index(f"/commits/{FIRST}/")]
    assert f'href="{PR}checks/?sha={MIDDLE}"' in middle
    assert '<span class="ci ci-failure"><span class="sr-only">Failed</span></span>' in middle
    assert "commit-ci" not in html[html.index(f"/commits/{FIRST}/") :]  # no checks, no glyph


def test_the_latest_test_at_a_commit_is_shown_with_it(local_client):
    page(local_client, PR)  # saves the pull request
    pull = PullRequest.objects.get(repository__full_name="jwoglom/TandemKit", number=9004)
    user = get_user_model().objects.first()
    older = make_run(user, pull, state="completed", conclusion="success", verdict="broken")
    newer = make_run(user, pull, state="completed", conclusion="success", verdict="works")
    other = make_run(
        user, pull, state="completed", conclusion="success", head_sha_at_request=MIDDLE
    )
    html = page(local_client, PR + "commits/")
    head = html[html.index(f"/commits/{HEAD}/") : html.index(f"/commits/{MIDDLE}/")]
    assert f'<a href="{newer.path}">' in head and "Works as expected" in head
    assert older.path not in html
    assert other.path not in head
    assert page(local_client, PR + f"commits/{HEAD}/").count(newer.path) >= 1


def test_the_commits_list_says_so_when_github_cannot_be_reached(local_client):
    page(local_client, PR + "commits/")
    simulate_outage(True)
    html = page(local_client, PR + "commits/")
    assert "GitHub could not be reached just now" in html
    assert "The commits could not be loaded." in html


# ---------------------------------------------------------------- one commit


def test_a_commit_page_has_its_message_and_buttons_to_the_next_and_older(local_client):
    html = page(local_client, PR + f"commits/{FIRST}/")
    assert "No previous commit" in html and "Next commit" in html
    assert f'href="{PR}commits/{MIDDLE}/" title="Next commit"' in html
    assert '<h2 class="m-h2">Add the last-contact row</h2>' in html
    assert "<p>The pump manager records when each status response arrives" in html
    html = page(local_client, PR + f"commits/{MIDDLE}/")
    assert f'href="{PR}commits/{FIRST}/" title="Previous commit"' in html
    assert f'href="{PR}commits/{HEAD}/" title="Next commit"' in html
    html = page(local_client, PR + f"commits/{HEAD}/")
    assert f'href="{PR}commits/{MIDDLE}/" title="Previous commit"' in html
    assert "No next commit" in html
    assert '<span class="tag">head</span>' in html
    assert "committed 3 days ago" in html


def test_a_commit_page_shows_that_commits_files_with_its_checks_and_threads(local_client):
    html = page(local_client, PR + f"commits/{MIDDLE}/")
    assert sections(html) == [file_anchor(ROW_FILE)]
    assert "1 file changed" in html
    row = section(html, ROW_FILE)
    assert "Resolved" in row and "inline-resolved" in row  # written on this commit
    assert "inline-annot" not in row  # its annotation is on another file, which it does not change
    html = page(local_client, PR + f"commits/{FIRST}/")
    assert len(sections(html)) == 3 and "3 files changed" in html
    assert "inline-resolved" not in html  # that thread was written on the middle commit
    assert "Should this sit above Status?" in html  # this one on the first


def test_a_commit_is_found_by_a_longer_prefix_and_not_by_a_wrong_one(local_client):
    sha = commits_of_the_pull()[1].sha
    assert "Format the time as relative" in page(local_client, PR + f"commits/{sha}/")
    assert "Format the time as relative" in page(local_client, PR + f"commits/{sha[:10]}/")
    for wrong in ("deadbee", "0" * 40, "e02d6b0"):
        page(local_client, PR + f"commits/{wrong}/", status=404)
    page(local_client, PR + "commits/e02d6b/", status=404)  # fewer than seven digits
    page(local_client, PR + "commits/E02D6B1/", status=404)


def test_a_commit_page_survives_an_outage(local_client):
    page(local_client, PR + f"commits/{MIDDLE}/")
    simulate_outage(True)
    html = page(local_client, PR + f"commits/{MIDDLE}/")
    assert "GitHub could not be reached just now" in html
    assert "This commit could not be loaded." in html


def test_a_commit_message_is_shown_as_escaped_text(tweak, local_client):
    def worse(commits, *args):
        head = replace(
            commits[-1], message="<img src=x onerror=alert(1)> title\n\n<script>alert('b')</script>"
        )
        return [*commits[:-1], head]

    tweak(pull_commits=worse)
    html = page(local_client, PR + f"commits/{HEAD}/")
    assert "<img src=x" not in html and "<script>alert" not in html
    assert "&lt;img src=x onerror=alert(1)&gt; title" in html
    assert "<p>&lt;script&gt;alert(&#x27;b&#x27;)&lt;/script&gt;</p>" in html
    assert "&lt;img src=x" in page(local_client, PR + "commits/")


# ---------------------------------------------------------------- Files changed


def test_all_commits_list_every_file_in_the_tree_and_below(local_client):
    html = page(local_client, PR + "files/")
    assert len(sections(html)) == 4
    assert re.findall(r'class="mono file-path">([^<]*)<', html) == [
        STATUS_FILE,
        ROW_FILE,
        SETTINGS_FILE,
        TESTS_FILE,
    ]
    assert re.findall(r'<span class="ft-name">([^<]*)</span></summary>', html) == [
        "TandemKit",
        "PumpManager",
        "Settings",
        "TandemKitTests",
    ]
    assert f'href="#{file_anchor(ROW_FILE)}"' in html
    head = commits_of_the_pull()[-1].sha
    assert f'href="https://github.com/jwoglom/TandemKit/blob/{head}/{ROW_FILE}"' in html
    assert "View file ↗" in html
    assert '<span class="add">+25</span>' in section(html, ROW_FILE)
    settings = section(html, SETTINGS_FILE)
    assert '<span class="add">+6</span> <span class="del">−1</span>' in settings
    assert "Changes in" not in html  # no note for all commits
    assert "Only files with CI errors" in html and "Only non-test files" in html
    assert 'placeholder="Filter files…"' in html


def test_the_rows_have_line_anchors_and_the_code_is_highlighted(local_client):
    html = page(local_client, PR + "files/")
    row = section(html, SETTINGS_FILE)
    anchor = file_anchor(SETTINGS_FILE)
    assert f'<tr class="add" id="{anchor}-R114">' in row
    assert f'<tr class="del" id="{anchor}-L114">' in row
    assert f'<tr id="{anchor}-R113">' in row  # context lines are addressed by the new side
    assert '<span class="n">LastContactRow</span>' in row
    assert '<tr class="hunk">' in row and "@@ -112," in row


def test_the_filter_attributes_say_which_files_have_errors_comments_and_are_not_tests(local_client):
    html = page(local_client, PR + "files/")
    assert 'data-errors="1" data-comments="2" data-nontest="1"' in tree_item(html, ROW_FILE)
    assert 'data-errors="1" data-comments="2" data-nontest="1"' in tree_item(html, SETTINGS_FILE)
    assert 'data-errors="0" data-comments="0" data-nontest="1"' in tree_item(html, STATUS_FILE)
    assert 'data-errors="0" data-comments="0" data-nontest="0"' in tree_item(html, TESTS_FILE)
    assert '<span class="ft-badge ci ci-failure">1<span class="sr-only"> CI errors</span>' in html
    assert '<span class="sr-only"> comments</span>' in html


def test_ci_annotations_and_threads_sit_under_their_lines(local_client):
    html = page(local_client, PR + "files/")
    row, anchor = section(html, ROW_FILE), file_anchor(ROW_FILE)
    assert (
        row.index(f'id="{anchor}-R22"')
        < row.index("inline-annot")
        < row.index(f'id="{anchor}-R23"')
    )
    assert "Line should be 120 characters or less; currently 137" in row
    assert '<span class="ci ci-failure">SwiftLint</span>' in row
    # the resolved conversation is folded, tagged, and opens on GitHub
    assert (
        row.index(f'id="{anchor}-R9"')
        < row.index("inline-resolved")
        < row.index(f'id="{anchor}-R10"')
    )
    assert (
        '<details class="inline-box inline-resolved"><summary><span class="tag">Resolved</span>'
        in row
    )
    assert '<details class="inline-box inline-resolved" open' not in row
    assert ">Open on GitHub ↗</a>" in row
    settings, anchor = section(html, SETTINGS_FILE), file_anchor(SETTINGS_FILE)
    spot = settings.index('id="thread-')
    assert settings.index(f'id="{anchor}-R114"') < spot < settings.index(f'id="{anchor}-R115"')
    assert settings.index(f'id="{anchor}-R118"') < settings.index("Lines should not have trailing")
    assert "Should this sit above Status?" in settings and "Keeping it next to Status" in settings
    assert ">Reply on GitHub ↗</a>" in settings
    assert (
        'href="https://github.com/jwoglom/TandemKit/pull/9004#discussion_r3100000001"' in settings
    )
    assert "offdiff" not in html  # everything found its line


def test_one_commit_shows_the_threads_written_on_it_and_that_commits_annotations(local_client):
    html = page(local_client, PR + f"files/?commits={MIDDLE}")
    assert sections(html) == [file_anchor(ROW_FILE)]
    assert f"Changes in {linked(MIDDLE)} only: 1 file," in html
    assert '<span class="add">+5</span> <span class="del">−1</span>' in html
    assert f'<a href="{PR}files/">Show all commits</a>' in html
    assert 'data-current="e02d6b1"' in html
    assert re.search(
        r'<span class="commit-pick-label"><span class="mono">e02d6b1</span> Format', html
    )
    assert "inline-resolved" in html
    assert "Should this sit above Status?" not in html
    html = page(local_client, PR + f"files/?commits={FIRST}")
    assert "Should this sit above Status?" in html and "inline-resolved" not in html
    assert "inline-annot" not in html  # no checks on that commit
    assert len(sections(html)) == 3 and "Changes in" in html
    html = page(local_client, PR + f"files/?commits={HEAD}")
    assert sections(html) == [file_anchor(ROW_FILE), file_anchor(TESTS_FILE)]
    assert "Line should be 120 characters or less" in html  # the head's annotations
    assert "inline-resolved" not in html  # written on the middle commit


def test_a_range_compares_the_parent_of_its_first_commit_to_its_last(local_client, spy):
    commits = commits_of_the_pull()
    html = page(local_client, PR + f"files/?commits={FIRST}..{MIDDLE}")
    assert (
        "compare_files",
        "jwoglom/TandemKit",
        commits[0].parents[0],
        commits[1].sha,
    ) in spy.calls
    assert len(sections(html)) == 3
    assert f"Changes in 2 commits, {linked(FIRST)} to {linked(MIDDLE)}: 3 files" in html
    assert 'data-current="a17c3d0..e02d6b1"' in html
    assert re.search(r"2 commits <span class=\"mono\">a17c3d0…e02d6b1</span>", html)
    options = re.findall(r'<a class="commit-opt( here)?" href="[^"]*" data-sha="(\w+)"', html)
    assert options == [(" here", FIRST), (" here", MIDDLE), ("", HEAD)]
    # the threads of both commits, the annotations of the last
    assert "Should this sit above Status?" in html and "inline-resolved" in html
    assert "Lines should not have trailing whitespace" in html
    reversed_html = page(local_client, PR + f"files/?commits={MIDDLE}..{FIRST}")
    assert 'data-current="a17c3d0..e02d6b1"' in reversed_html
    assert sections(reversed_html) == sections(html)


def test_a_range_of_one_commit_is_that_commit(local_client):
    html = page(local_client, PR + f"files/?commits={MIDDLE}..{MIDDLE}")
    assert 'data-current="e02d6b1"' in html and sections(html) == [file_anchor(ROW_FILE)]


def test_a_commit_picker_option_links_to_that_commit_and_keeps_the_project(local_client):
    html = page(local_client, PR + "files/?project=trio")
    assert f'href="{PR}files/?project=trio&amp;commits={MIDDLE}" data-sha="{MIDDLE}"' in html
    assert 'data-commit-pick data-current="all"' in html
    assert "Shift-click to select a range" in html
    assert re.search(r'class="commit-opt commit-all here" href="[^"]*"', html)


@pytest.mark.parametrize(
    "commits",
    [
        "deadbee",
        f"{FIRST}..deadbee",
        f"deadbee..{FIRST}",
        f"{FIRST}..",
        f"..{FIRST}",
        "a17c3d",
        "a..b..c",
        "zzzzzzz",
        f"{FIRST}...{HEAD}",
    ],
)
def test_a_commit_that_is_not_in_the_pull_request_is_a_404(local_client, commits):
    page(local_client, PR + f"files/?commits={commits}", status=404)


def test_a_file_without_a_patch_says_so_and_links_to_github(tweak, local_client):
    def with_binary(listed, *args):
        extra = FileChange("assets/<b>pump</b>.png", "assets/old.png", "renamed", 0, 0, None)
        return FileList((*listed.files, extra), complete=False)

    tweak(pull_files=with_binary)
    html = page(local_client, PR + "files/")
    path = "assets/&lt;b&gt;pump&lt;/b&gt;.png"
    anchor = file_anchor("assets/<b>pump</b>.png")
    block = html[html.index(f'<details class="file" id="{anchor}"') :]
    assert f"assets/old.png → {path}" in block
    assert "This diff is not shown." in block and "<table" not in block.split("</details>")[0]
    assert 'href="https://github.com/jwoglom/TandemKit/pull/9004/files"' in block
    assert "The list of files is cut short" in html
    assert "<b>pump</b>" not in html
    assert 'data-path="assets/&lt;b&gt;pump&lt;/b&gt;.png"' in html
    assert "ft-renamed" in html


def test_notes_on_lines_the_diff_does_not_have_are_listed_at_the_top_of_the_file(
    tweak, local_client
):
    def more_threads(threads, *args):
        first = threads[0]
        gone = replace(first, path=ROW_FILE, line=None, original_line=None, outdated=True)
        far = replace(first, path=ROW_FILE, line=900, original_line=900)
        return [*threads, gone, far]

    def more_notes(notes, *args):
        return (
            [*notes, dataclasses.replace(notes[0], path=ROW_FILE, start_line=700, end_line=700)]
            if notes
            else notes
        )

    tweak(review_threads=more_threads, check_annotations=more_notes)
    html = page(local_client, PR + "files/")
    row = section(html, ROW_FILE)
    top = row[row.index('<div class="offdiff">') : row.index('<div class="diff-wrap">')]
    assert "line 700" in top and "line 22" not in top
    assert top.count("inline-box") >= 2  # the annotation and the thread at line 900
    assert "Should this sit above Status?" in top  # the thread at line 900
    assert top.count('class="inline-box"') == 1
    # an outdated thread is not shown at all on the whole pull request
    assert html.count("Should this sit above Status?") == 2  # the original and the one at line 900


def test_review_comments_are_cleaned_and_links_are_only_to_github(tweak, local_client):
    def worse(threads, *args):
        comment = threads[0].comments[0]
        bad = replace(
            comment,
            body_html="<p>ok</p><script>alert(1)</script><img src=x onerror=alert(1)>",
            html_url="javascript:alert(1)",
        )
        return [replace(threads[0], comments=(bad, *threads[0].comments[1:])), *threads[1:]]

    tweak(review_threads=worse)
    html = page(local_client, PR + "files/")
    settings = section(html, SETTINGS_FILE)
    assert "<script>" not in html and "onerror" not in html
    assert "<p>ok</p>" in settings
    assert "Reply on GitHub" not in settings  # the link is the first comment's, and is not GitHub's
    assert "javascript:" not in html


def test_files_survive_an_outage_on_every_tab(local_client):
    for path in ("files/", f"files/?commits={MIDDLE}", f"files/?commits={FIRST}..{MIDDLE}"):
        page(local_client, PR + path)
    simulate_outage(True)
    for path in ("files/", f"files/?commits={MIDDLE}", f"files/?commits={FIRST}..{MIDDLE}"):
        html = page(local_client, PR + path)
        assert "GitHub could not be reached just now" in html
        assert "The changed files could not be loaded." in html


def test_file_paths_are_escaped(tweak, local_client):
    def renamed(listed, *args):
        first = replace(listed.files[0], path='x/"><img src=x>/<script>.swift')
        return FileList((first, *listed.files[1:]), listed.complete)

    tweak(pull_files=renamed)
    html = page(local_client, PR + "files/")
    assert "<img src=x>" not in html and "<script>.swift" not in html
    assert "x/&quot;&gt;&lt;img src=x&gt;/&lt;script&gt;.swift" in html


# ---------------------------------------------------------------- Checks


def test_the_head_is_shown_with_the_first_failed_check_open(local_client):
    html = page(local_client, PR + "checks/")
    assert '<option value="4d2e8f6" selected>4d2e8f6 (head) Say “Waiting for pump”' in html
    assert re.findall(r'<option value="(\w+)"', html) == [HEAD, MIDDLE, FIRST]
    assert '<form method="get" class="row" data-autosubmit>' in html
    assert (
        '<span class="ci ci-failure">1 failed</span> <span class="ci ci-running">1 running</span> <span class="ci ci-success">4 passed</span>'
        in html
    )
    assert re.findall(r'<p class="checks-group">([^<]*)</p>', html) == [
        "lint",
        "build",
        "CodeQL",
        "test",
        "Commit statuses",
    ]
    here = re.findall(r'<a href="([^"]*)" class="here" aria-current="true">', html)
    assert here == [f"{PR}checks/?check=run-73000000101"]
    assert '<h2 class="m-h2" id="check-title">lint / SwiftLint</h2>' in html
    assert '<span class="ci ci-failure">Failed</span>' in html
    assert "1m 12s, 3 days ago" in html
    assert "Log on GitHub ↗" in html
    assert "awaiting approval" not in html


def test_a_failed_job_shows_its_steps_annotations_and_the_end_of_its_log(local_client):
    html = page(local_client, PR + "checks/")
    steps = re.findall(
        r'<li class="step (step-\w+)"><span class="step-mark">(.)</span><span class="step-name">([^<]*)</span><span class="muted">([^<]*)</span>',
        html,
    )
    assert steps == [
        ("step-success", "✓", "Set up job", "2s"),
        ("step-success", "✓", "Check out the code", "1s"),
        ("step-success", "✓", "Install SwiftLint", "18s"),
        ("step-failure", "✕", "Run SwiftLint", "47s"),
        ("step-skipped", "–", "Upload the SARIF report", "skipped"),
    ]
    assert '<h3 class="m-h2">3 errors</h3>' in html  # two violations, and GitHub's exit code
    anchor = file_anchor(ROW_FILE)
    assert f'<a class="mono" href="{PR}files/#{anchor}-R22">{ROW_FILE}:22</a>' in html
    assert "End of the log of “Run SwiftLint”" in html
    log = html[html.index('<pre class="log">') : html.index("</pre>")]
    assert log.count('<span class="log-err">') == 3  # two violations, and the exit code
    assert "Done linting! Found 2 violations" in log and 'log-err">Done' not in log
    assert '<span class="log-err">##[error]Process completed with exit code 2.</span>' in log
    assert "errors in the log" not in html  # the annotations say why it failed


LINT_JOB = "https://github.com/jwoglom/TandemKit/actions/runs/82000000001/job/73000000101"
TESTS_JOB = "https://github.com/jwoglom/TandemKit/actions/runs/82000000014/job/73000000204"


def annotation_items(html):
    start = html.index('<ul class="annot-list">', html.index("3 errors</h3>"))
    return re.findall(r"<li>(.*?)</li>", html[start : html.index("</ul>", start)])


def test_each_annotation_on_the_checks_tab_also_links_to_its_line_in_the_job_log(local_client):
    items = annotation_items(page(local_client, PR + "checks/"))
    anchor = file_anchor(SETTINGS_FILE)
    assert items == [
        # worded otherwise in the log, so not found there: the step that failed
        f'<a class="mono" href="{PR}files/#{file_anchor(ROW_FILE)}-R22">{ROW_FILE}:22</a>'
        f'<a class="annot-link" href="{LINT_JOB}#step:4" title="Step 4 “Run SwiftLint” in the job log" target="_blank" rel="noopener noreferrer">'
        '<span class="annot-msg">Line should be 120 characters or less; currently 137 (line_length)</span>'
        '<span class="annot-go" aria-hidden="true">↗</span><span class="sr-only"> in the job log</span></a>',
        f'<a class="mono" href="{PR}files/#{anchor}-R118">{SETTINGS_FILE}:118</a>'
        f'<a class="annot-link" href="{LINT_JOB}#step:4:11" title="Line 11 of step 4 “Run SwiftLint” in the job log" target="_blank" rel="noopener noreferrer">'
        '<span class="annot-msg">Lines should not have trailing whitespace (trailing_whitespace)</span>'
        '<span class="annot-go" aria-hidden="true">↗</span><span class="sr-only"> in the job log</span></a>',
        # GitHub's own names no file, and its line is the one in the step
        '<span class="mono">.github:13</span>'
        f'<a class="annot-link" href="{LINT_JOB}#step:4:13" title="Line 13 of step 4 “Run SwiftLint” in the job log" target="_blank" rel="noopener noreferrer">'
        '<span class="annot-msg">Process completed with exit code 2.</span>'
        '<span class="annot-go" aria-hidden="true">↗</span><span class="sr-only"> in the job log</span></a>',
    ]


def test_the_rail_and_the_checks_tab_link_an_error_to_the_same_line(local_client):
    rail = page(local_client, PR).split('<aside class="pr-rail')[1]
    tab = page(local_client, PR + "checks/")
    in_rail = re.findall(r'class="annot-link" href="([^"]+)"', rail)
    in_tab = re.findall(r'class="annot-link" href="([^"]+)"', tab)
    assert in_rail == [f"{LINT_JOB}#step:4", f"{LINT_JOB}#step:4:11"]
    assert in_tab[:2] == in_rail


def test_a_job_that_failed_with_errors_in_its_log_only_lists_them_each_linked_to_its_line(
    local_client,
):
    html = page(local_client, PR + f"checks/?sha={MIDDLE}&check=run-73000000204")
    assert '<h2 class="m-h2" id="check-title">test / unit tests (iOS 18)</h2>' in html
    start = html.index('<h3 class="m-h2">2 errors in the log</h3>')
    errors = re.findall(r"<li>(.*?)</li>", html[start : html.index("</ul>", start)])
    tests = "TandemKitTests/PumpSettingsViewModelTests.swift"
    assert errors == [
        f'<a class="annot-link" href="{TESTS_JOB}#step:3:7" title="{tests}:31, line 7 of step 3 “Run tests” in the job log" target="_blank" rel="noopener noreferrer">'
        f'<span class="mono">{tests}:31</span> <span class="annot-msg">-[TandemKitTests.PumpSettingsViewModelTests testRowOrder] : XCTAssertEqual failed: (&quot;Reservoir&quot;) is not equal to (&quot;Last contact&quot;)</span>'
        '<span class="annot-go" aria-hidden="true">↗</span><span class="sr-only"> in the job log</span></a>',
        f'<a class="annot-link" href="{TESTS_JOB}#step:3:10" title="{tests}:52, line 10 of step 3 “Run tests” in the job log" target="_blank" rel="noopener noreferrer">'
        f'<span class="mono">{tests}:52</span> <span class="annot-msg">-[TandemKitTests.PumpSettingsViewModelTests testLastContactText] : XCTAssertEqual failed: (&quot;3 min ago&quot;) is not equal to (&quot;3 minutes ago&quot;)</span>'
        '<span class="annot-go" aria-hidden="true">↗</span><span class="sr-only"> in the job log</span></a>',
    ]
    # the errors come before GitHub's own annotation, which links to its own line
    assert html.index("2 errors in the log") < html.index('<span class="mono">.github:14</span>')
    assert f'href="{TESTS_JOB}#step:3:14"' in html


def test_text_from_the_log_stays_escaped_and_out_of_the_links(tweak, local_client):
    def hostile(log, *args):
        lines = list(log.lines)
        stamp = lines[6][:29]  # the first error's line, with its timestamp
        lines[6] = (
            f'{stamp}/x/work/TandemKit/TandemKit/T/A"><script>x</script>.swift:31: error: '
            '"><img src=x onerror=alert(1)> #step:9:9 https://evil.example/'
        )
        return replace(log, lines=tuple(lines))

    tweak(job_log=hostile)
    html = page(local_client, PR + f"checks/?sha={MIDDLE}&check=run-73000000204")
    assert "<script>x" not in html and "<img src=x" not in html
    assert (
        '<span class="mono">T/A&quot;&gt;&lt;script&gt;x&lt;/script&gt;.swift:31</span> '
        '<span class="annot-msg">&quot;&gt;&lt;img src=x onerror=alert(1)&gt; #step:9:9 '
        "https://evil.example/</span>"
    ) in html
    assert f'href="{TESTS_JOB}#step:3:7"' in html  # still its own line, from numbers only
    assert not re.search(r'href="[^"]*(evil|#step:9)', html)


def test_another_check_and_a_running_one(local_client):
    html = page(local_client, PR + "checks/?check=run-73000000102")
    assert '<h2 class="m-h2" id="check-title">build / TandemKit (iOS 18)</h2>' in html
    assert '<span class="ci ci-running">Running</span>' in html
    assert re.findall(r'class="step (step-\w+)"><span class="step-mark">(.)</span>', html)[-2:] == [
        ("step-in_progress", "◐"),
        ("step-queued", "◌"),
    ]
    assert "so far" in html
    assert "End of the log" not in html  # only a finished job's log is read
    assert f'href="{PR}checks/?check=run-73000000103"' in html


def test_a_passed_job_with_no_annotations(local_client):
    html = page(local_client, PR + "checks/?check=run-73000000103")
    assert "TandemKit (iOS 17)" in html and '<span class="ci ci-success">Passed</span>' in html
    assert 'class="annot-list"' not in html
    assert "Build succeeded." in html and "log-err" not in html


def test_a_commit_status_shows_its_description_and_a_link_when_its_target_is_safe(local_client):
    html = page(local_client, PR + "checks/?check=status-DCO")
    assert '<h2 class="m-h2" id="check-title">DCO</h2>' in html
    assert "<p>All commits are signed off</p>" in html
    assert (
        '<a class="pr-github" href="https://dco-check.example.org/details/jwoglom/TandemKit/9004" target="_blank" rel="noopener noreferrer">Details ↗</a>'
        in html
    )
    assert 'class="steps"' not in html and "Log on GitHub" not in html


def test_a_status_whose_target_is_not_a_web_address_gets_no_link(tweak, local_client):
    def unsafe(checks, *args):
        bad = (
            replace(checks.statuses[0], target_url="javascript:alert(1)")
            if checks.statuses
            else None
        )
        return replace(checks, statuses=(bad,) if bad else ())

    tweak(commit_checks=unsafe)
    html = page(local_client, PR + "checks/?check=status-DCO")
    assert "javascript:" not in html
    assert "Details ↗" not in html and "<p>All commits are signed off</p>" in html


def test_skipped_checks_are_counted_on_their_own(tweak, local_client):
    def one_skipped(checks, *args):
        first = next(i for i, r in enumerate(checks.runs) if r.conclusion == "success")
        runs = list(checks.runs)
        runs[first] = replace(runs[first], conclusion="skipped")
        return replace(checks, runs=tuple(runs))

    tweak(commit_checks=one_skipped)
    html = page(local_client, PR + "checks/")
    assert (
        '<span class="ci ci-failure">1 failed</span> <span class="ci ci-running">1 running</span> '
        '<span class="ci ci-success">3 passed</span> <span class="ci ci-skipped">1 skipped</span>'
        in html
    )
    assert '<span class="ci ci-skipped"><span class="sr-only">Skipped</span>' in html  # its row
    overview = page(local_client, PR)
    rail = overview[overview.index('class="passed"') :]
    assert re.search(
        r'ci-success">3 passed</span> <span class="ci ci-skipped">1 skipped</span>', rail
    )
    assert 'ci-skipped">1 skipped</span></summary>' in overview  # the head push's checks
    commits = page(local_client, PR + "commits/")
    assert "ci-skipped" in commits


def test_an_unknown_check_falls_back_to_the_default(local_client):
    html = page(local_client, PR + "checks/?check=nope")
    assert '<h2 class="m-h2" id="check-title">lint / SwiftLint</h2>' in html


def test_the_checks_of_an_older_commit(local_client):
    html = page(local_client, PR + f"checks/?sha={MIDDLE}")
    assert f'<option value="{MIDDLE}" selected>' in html
    assert (
        '<span class="ci ci-failure">2 failed</span> <span class="ci ci-success">3 passed</span>'
        in html
    )
    assert f"?sha={MIDDLE}&amp;check=run-" in html
    assert re.findall(r'<p class="checks-group">([^<]*)</p>', html) == [
        "lint",
        "test",
        "build",
        "CodeQL",
    ]
    here = re.findall(r'<a href="[^"]*" class="here" aria-current="true">', html)
    assert len(here) == 1
    assert '<h2 class="m-h2" id="check-title">lint / SwiftLint</h2>' in html
    assert (
        f'href="{PR}files/?commits={MIDDLE}#' in html
    )  # annotations link to that commit's changes
    # a longer prefix names the same commit
    sha = commits_of_the_pull()[1].sha
    assert f'<option value="{MIDDLE}" selected>' in page(
        local_client, PR + f"checks/?sha={sha[:12]}"
    )


def test_a_commit_with_no_checks_says_so(local_client):
    html = page(local_client, PR + f"checks/?sha={FIRST}")
    assert "No checks have run on this commit." in html
    assert "checks-nav" not in html


def test_an_unknown_commit_on_the_checks_tab_is_a_404(local_client):
    for wrong in ("deadbee", "abc", "zzzzzzz"):
        page(local_client, PR + f"checks/?sha={wrong}", status=404)


def test_workflows_held_back_for_approval_are_announced(local_client):
    html = page(local_client, "/pr/nightscout/nocturne/9020/checks/")
    assert "<strong>2 workflows awaiting approval.</strong>" in html
    assert (
        'href="https://github.com/nightscout/nocturne/actions?query=event%3Apull_request+is%3Aaction_required"'
        in html
    )
    assert "Review on GitHub ↗" in html
    assert "No checks have run on this commit." in html


def test_log_lines_are_escaped_and_errors_marked(tweak, local_client):
    lines = ("all <b>fine</b>", "an ERROR in <i>x</i>", "failed? no", "##[error]boom & bust")
    tweak(job_log=lambda log, *args: replace(log, lines=lines))
    html = page(local_client, PR + "checks/")
    log = html[html.index('<pre class="log">') : html.index("</pre>")]
    assert "<b>" not in log and "<i>" not in log
    assert "all &lt;b&gt;fine&lt;/b&gt;\n" in log
    assert '<span class="log-err">an ERROR in &lt;i&gt;x&lt;/i&gt;</span>' in log
    assert '<span class="log-err">##[error]boom &amp; bust</span>' in log
    assert "\nfailed? no\n" in log and 'err">failed' not in log


def test_names_on_the_checks_tab_are_escaped(tweak, local_client):
    def renamed(checks, *args):
        runs = tuple(
            replace(run, name="<script>x</script>", workflow="<i>w</i>") for run in checks.runs
        )
        status = tuple(
            replace(s, description="<b>d</b>", context="<u>c</u>") for s in checks.statuses
        )
        return CommitChecks(checks.sha, runs, status, checks.awaiting_approval, checks.approval_url)

    tweak(commit_checks=renamed)
    html = page(local_client, PR + "checks/")
    assert "<script>x" not in html and "<i>w</i>" not in html
    assert "&lt;script&gt;x&lt;/script&gt;" in html and "&lt;i&gt;w&lt;/i&gt;" in html


def test_checks_survive_an_outage(local_client):
    page(local_client, PR + "checks/")
    simulate_outage(True)
    html = page(local_client, PR + "checks/")
    assert "GitHub could not be reached just now" in html
    assert "The checks could not be loaded." in html
    # a named commit cannot be looked up, so the head is shown
    assert "GitHub could not be reached just now" in page(
        local_client, PR + f"checks/?sha={MIDDLE}"
    )


def test_every_tab_keeps_the_project_it_was_opened_from(local_client):
    html = page(local_client, PR + "commits/?project=trio")
    assert f'href="{PR}commits/{HEAD}/?project=trio"' in html
    assert f'href="{PR}checks/?project=trio"' in html
    html = page(local_client, PR + "checks/?project=trio")
    assert '<input type="hidden" name="project" value="trio">' in html
    assert f'href="{PR}checks/?project=trio&amp;check=' in html


# ---------------------------------------------------------------- the old mock-ups are gone


def test_no_template_still_carries_the_mock_banner_or_the_v2_switch():
    from pathlib import Path

    root = Path(__file__).resolve().parent.parent / "templates" / "pulls"
    for name in ("pr_commits", "pr_commit", "pr_files", "pr_checks", "_diff_layout", "_commit_row"):
        text = (root / f"{name}.html").read_text()
        assert "MOCK-UP" not in text and "v=2" not in text
    assert not list(root.glob("*mockup*"))


# ---------------------------------------------------------------- where a range's threads go


def _range_view(thread_commit, side="RIGHT"):
    """Commit A wrote "target" as line 2 of f.swift; commit B then put three lines above it.
    The range A..B shows the file as B has it, where "target" is line 5."""
    from datetime import UTC, datetime

    from github.gateway import FileChange, FileList, ReviewThread, ThreadComment
    from pulls import files_view

    a, b = "a" * 40, "b" * 40
    patch = "@@ -0,0 +1,6 @@\n+x1\n+x2\n+x3\n+l1\n+target\n+l3"
    files = FileList((FileChange("f.swift", "", "added", 6, 0, patch),))
    comment = ThreadComment(
        "another-example",
        "<p>about target</p>",
        datetime(2026, 11, 20, tzinfo=UTC),
        "https://github.com/x/y/pull/1#r1",
        None,
    )
    thread = ReviewThread(
        "f.swift", 5, 2, side, False, False, {"a": a, "b": b}[thread_commit], (comment,)
    )

    class Data:
        def threads(self):
            return [thread]

        def checks(self, sha):
            return None

    class Pull:
        repo = "nightscout/Trio"

    view = files_view.build_diff(
        Pull(),
        Data(),
        [],
        files,
        notes_at=b,
        threads_on=frozenset({a, b}),
        view_at=b,
        github_diff_url="",
    )
    return view.sections[0]


def test_a_thread_written_on_an_earlier_commit_of_a_range_is_listed_not_misplaced(db):
    section = _range_view("a")
    assert '<tr class="inline"' not in str(section.table)
    assert "about target" in str(section.loose)


def test_a_thread_written_on_the_last_commit_of_a_range_goes_under_its_line(db):
    section = _range_view("b")
    table = str(section.table)
    before = table.split('<tr class="inline"')[0].rsplit("<tr", 1)[1]
    assert ">x2<" in before  # line 2 of the file as the last commit has it


def test_a_left_side_thread_in_a_range_is_listed(db):
    section = _range_view("b", side="LEFT")
    assert '<tr class="inline"' not in str(section.table)
    assert "about target" in str(section.loose)
