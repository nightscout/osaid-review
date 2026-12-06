"""A commit shown by its short sha links to the commit by its full sha, which is also the link's
title: to this app's page of it when it is one of the pull request's commits, and to GitHub's page
of it otherwise (a commit from before a force-push, of the base branch, or of another repository).
First the helper (repo_tags.commit_link), then each kind of page that shows one."""

import re
from types import SimpleNamespace

import pytest
from django.contrib.auth import get_user_model
from django.template import Context, Template

from github import get_gateway
from github.gateway import FORCE_PUSH, Timeline, TimelineEvent
from registry.templatetags.repo_tags import CommitTarget, commit_target
from tests.autofill_helpers import TANDEM_HEAD
from tests.follow_helpers import SHA, make_pull, make_run
from tests.pulls_helpers import Spy, body, hand_gateway, post

APP = "example-org/app"
APP_PATH = "/pr/example-org/app/7/"
HEAD = "4d2e8f6a0c1b3957e8d7c6b5a4f3e2d1c0b9a8f7"
OLDER = "a17c3d0e5f6b8294c1d3a7e0b9f2c4d68e1a5b37"
GONE = "c0ffee0" + "1" * 33  # a commit of the repository that is not one of the pull request's
ELSEWHERE = "9d3c0aa" + "0" * 33  # a commit of another repository
NEW_HEAD = "e" * 40
EXTERNAL = 'target="_blank" rel="noopener noreferrer"'

TANDEM = "jwoglom/TandemKit"
HAND = "/pr/jwoglom/TandemKit/9004/"
FIRST = "a17c3d0e5f6b8294c1d3a7e0b9f2c4d68e1a5b37"  # TandemKit#9004's first commit, invented


def pull(pk=1, head=HEAD):
    """Enough of a pull request for the helper."""
    return SimpleNamespace(pk=pk, repo=APP, number=7, head_sha=head, path=APP_PATH)


def render(source: str, **context) -> str:
    return Template("{% load repo_tags %}" + source).render(Context(context))


def here(sha: str, path: str = APP_PATH, project: str = "", cls: str = "sha") -> str:
    query = f"?project={project}" if project else ""
    return f'<a class="{cls} mono" href="{path}commits/{sha}/{query}" title="{sha}">{sha[:7]}</a>'


def on_github(sha: str, repo: str = APP, text: str = "") -> str:
    return (
        f'<a class="sha mono" href="https://github.com/{repo}/commit/{sha}" title="{sha}" '
        f"{EXTERNAL}>{text or sha[:7]}</a>"
    )


# ---------------------------------------------------------------- the helper


def test_a_commit_of_the_pull_request_links_to_its_page_here_by_the_full_sha():
    commits = frozenset({OLDER, HEAD})
    pr = pull()
    html = render("{% commit_link sha pr %}", sha=OLDER, pr=pr, pr_commits=commits)
    assert html == here(OLDER)
    # a short sha is made full from the pull request's commits, in the address and the title
    assert render("{% commit_link sha pr %}", sha=OLDER[:10], pr=pr, pr_commits=commits) == html
    assert render("{% commit_link sha pr %}", sha=OLDER.upper(), pr=pr, pr_commits=commits) == html


def test_the_address_keeps_the_project_the_page_was_opened_from():
    pr = pull()
    assert render("{% commit_link HEAD pr %}", HEAD=HEAD, pr=pr, context_project="trio") == here(
        HEAD, project="trio"
    )
    assert render(
        '{% commit_link HEAD pr project="loop" %}', HEAD=HEAD, pr=pr, context_project="trio"
    ) == here(HEAD, project="loop")


def test_without_the_list_of_commits_only_the_head_is_known_to_be_the_pull_requests():
    pr = pull()
    assert render("{% commit_link sha pr %}", sha=HEAD, pr=pr) == here(HEAD)
    assert render("{% commit_link sha pr %}", sha=HEAD[:7], pr=pr) == here(HEAD)
    # any other commit may have been pushed away: GitHub's page shows it whatever happened
    assert render("{% commit_link sha pr %}", sha=OLDER, pr=pr) == on_github(OLDER)


def test_a_commit_of_the_repository_that_is_not_the_pull_requests_goes_to_github():
    """From before a force-push, or of the base branch: this app's page of it would be a 404."""
    commits = frozenset({OLDER, HEAD})
    html = render("{% commit_link sha pr %}", sha=GONE, pr=pull(), pr_commits=commits)
    assert html == on_github(GONE)


def test_a_short_sha_nothing_makes_full_still_links_and_github_finds_it():
    """An older run recorded 10 digits; GitHub finds a commit by a short sha too."""
    html = render("{% commit_link sha pr %}", sha=GONE[:10], pr=pull(), pr_commits=frozenset())
    assert html == on_github(GONE[:10], text=GONE[:7])
    # two of the pull request's commits begin the same way: which one is not known
    twins = frozenset({"abcdef0" + "1" * 33, "abcdef0" + "2" * 33})
    html = render("{% commit_link sha pr %}", sha="abcdef0", pr=pull(), pr_commits=twins)
    assert html == on_github("abcdef0")


def test_a_commit_of_another_repository_goes_to_githubs_page_of_it_in_that_repository():
    html = render('{% commit_link sha pr repo="nightscout/Other" %}', sha=ELSEWHERE, pr=pull())
    assert html == on_github(ELSEWHERE, "nightscout/Other")
    assert render('{% commit_link sha repo="nightscout/Other" %}', sha=ELSEWHERE) == html
    # the pull request's own repository, named in another case, is still its own
    html = render('{% commit_link sha pr repo="Example-Org/App" %}', sha=HEAD, pr=pull())
    assert html == here(HEAD)


def test_only_the_page_s_own_pull_request_s_commits_are_read_from_the_context():
    other = pull(pk=2, head=NEW_HEAD)  # another pull request of the same repository
    html = render(
        "{% commit_link sha other %}", sha=OLDER, other=other, pr=pull(), pr_commits={OLDER}
    )
    assert html == on_github(OLDER)


def test_on_github_and_the_arrow_make_the_commit_rows_button():
    html = render(
        '{% commit_link sha pr cls="commit-sha" on_github=True arrow=True %}',
        sha=OLDER[:10],
        pr=pull(),
        pr_commits=frozenset({OLDER, HEAD}),
    )
    assert html == (
        f'<a class="commit-sha mono" href="https://github.com/{APP}/commit/{OLDER}" '
        f'title="{OLDER}" {EXTERNAL}>a17c3d0 ↗</a>'
    )


def test_inside_a_link_it_is_shown_without_one_and_titled():
    html = render("{% commit_link sha pr link=False %}", sha=HEAD, pr=pull())
    assert html == f'<span class="sha mono" title="{HEAD}">4d2e8f6</span>'


def test_what_is_not_a_sha_is_shown_as_it_was_and_never_breaks_the_page():
    assert render("{% commit_link sha pr %}", sha="", pr=pull()) == ""
    assert render("{% commit_link sha pr %}", sha=None, pr=pull()) == ""
    assert render("{% commit_link sha pr %}", sha="abc12", pr=pull()) == (
        '<span class="sha mono" title="abc12">abc12</span>'  # under seven digits
    )
    assert render("{% commit_link sha pr %}", sha="<b>x</b>", pr=pull()) == (
        '<span class="sha mono" title="&lt;b&gt;x&lt;/b&gt;">&lt;b&gt;x&lt;/b</span>'
    )
    # a repository that is not "owner/name" is no address to build
    html = render('{% commit_link sha repo="o/<b>" %}', sha=ELSEWHERE)
    assert html == f'<span class="sha mono" title="{ELSEWHERE}">9d3c0aa</span>'
    assert render("{% commit_link sha %}", sha=ELSEWHERE) == html  # no repository at all


def test_the_target_on_its_own():
    pr = pull()
    assert commit_target(HEAD[:8], pr=pr) == CommitTarget(f"{APP_PATH}commits/{HEAD}/", HEAD, False)
    assert commit_target(OLDER, pr=pr, commits={HEAD}) == CommitTarget(
        f"https://github.com/{APP}/commit/{OLDER}", OLDER, True
    )
    assert commit_target(HEAD, pr=pr, on_github=True).external
    assert commit_target("nope", pr=pr) is None


# ---------------------------------------------------------------- the pull request's tabs


def example_dev():
    return get_user_model().objects.get_or_create(username="example-dev")[0]


def tandem_pull():
    info = hand_gateway().get_pull(TANDEM, 9004)
    return make_pull(TANDEM, 9004, head_sha=info.head_sha, title=info.title)


class ForcePushed(Spy):
    """TandemKit#9004's conversation with a force-push at its end, from a commit that is no longer
    the pull request's to its head."""

    def pull_timeline(self, full_name, number):
        found = self.inner.pull_timeline(full_name, number)
        if number != 9004:
            return found
        push = TimelineEvent(
            FORCE_PUSH, found.events[-1].at, actor="example-dev", sha=TANDEM_HEAD, before_sha=GONE
        )
        return Timeline((*found.events, push), found.complete)


def page(client, path):
    response = client.get(path)
    assert response.status_code == 200, path
    return body(response)


def test_the_overview_links_pushes_force_pushes_and_tests(local_client, use_gateway):
    use_gateway(ForcePushed(hand_gateway()))
    pr = tandem_pull()
    make_run(example_dev(), pr, head_sha_at_request=GONE, state="completed", conclusion="success")
    html = page(local_client, HAND + "?project=trio")
    conversation = html[html.index('<ol class="tl" id="timeline">') :]
    assert f"<li>{here(FIRST, HAND, 'trio')} Add the last-contact row" in conversation
    assert (
        f"force-pushed from {on_github(GONE, TANDEM)} to {here(TANDEM_HEAD, HAND, 'trio')}"
        in conversation
    )
    run = conversation.split('<li class="tl-run">')[1]
    assert f" on {on_github(GONE, TANDEM)} " in run
    # the rail's card of the test is one link to the run: its sha is shown, titled, not linked
    card = re.search(r'<a class="rail-run"[^>]*>(.*?)</a>', html, re.S).group(1)
    assert f'<span class="sha mono" title="{GONE}">c0ffee0</span>' in card and "<a " not in card
    # the CI Checks card names the head
    assert (
        f'<a href="{HAND}checks/?project=trio">CI Checks</a> '
        f"{here(TANDEM_HEAD, HAND, 'trio', 'sha muted')}</h2>"
    ) in html


def test_the_agentic_testing_tab_links_the_commit_each_test_ran_on(local_client):
    pr = tandem_pull()
    me = example_dev()
    make_run(me, pr, state="completed", conclusion="success")
    make_run(me, pr, head_sha_at_request=GONE, state="completed", conclusion="success")
    html = page(local_client, HAND + "testing/?project=trio")
    table = html[html.index('<table class="table runs-compact">') : html.index("</table>")]
    assert f"Simulator test</a> on {here(TANDEM_HEAD, HAND, 'trio')}" in table
    assert f"Simulator test</a> on {on_github(GONE, TANDEM)}" in table
    # the heading's facts name the head on every tab
    assert f"<span>head {here(TANDEM_HEAD, HAND, 'trio')}</span>" in html


def test_the_commit_rows_button_opens_the_commit_on_github_by_its_full_sha(local_client):
    button = (
        f'<a class="commit-sha mono" href="https://github.com/{TANDEM}/commit/{FIRST}" '
        f'title="{FIRST}" {EXTERNAL}>a17c3d0 ↗</a>'
    )
    assert button in page(local_client, HAND + "commits/")
    assert button in page(local_client, HAND + "commits/a17c3d0/")


def test_the_list_links_the_commit_of_each_rows_latest_test(local_client):
    pr = tandem_pull()
    make_run(example_dev(), pr, state="completed", conclusion="success")
    html = page(local_client, "/")
    assert f" · {here(TANDEM_HEAD, HAND, 'trio')}</span>" in html


def test_the_confirm_page_links_the_commit_it_would_test(local_client):
    response = post(
        local_client,
        HAND + "test/",
        project="trio",
        strategy="simulator",
        f_agent_instructions="Open settings",
        f_pump="faketandem",
        f_pump_setup="walk",
        f_agent_minutes="45",
        f_trio="feature/x",
    )
    html = body(response)
    assert "Start this test?" in html
    assert f"<dt>Commit now</dt><dd>{here(TANDEM_HEAD, HAND, 'trio')} · pull request" in html


# ---------------------------------------------------------------- a run's page


@pytest.fixture
def me(client, gateway, django_user_model):
    user = django_user_model.objects.create(username="someone")
    client.force_login(user)
    return user


TRIO = "nightscout/Trio"
TRIO_PATH = "/pr/nightscout/Trio/9001/"


def earlier():
    """nightscout/Trio#9001's first commit (its head is SHA), as the invented GitHub has it."""
    first = get_gateway().pull_commits(TRIO, 9001)[0].sha
    assert first != SHA
    return first


def test_the_run_page_links_the_commit_it_was_started_on(client, me):
    run = make_run(me)
    assert f"<dt>Commit at start</dt><dd>{here(SHA, TRIO_PATH, 'trio')}</dd>" in page(
        client, run.path
    )
    # the pull request has moved on from it, and it is still one of the pull request's commits
    older = make_run(me, head_sha_at_request=earlier())
    assert (
        f"<dt>Commit at start</dt><dd>{here(earlier(), TRIO_PATH, 'trio')} "
        '<span class="tag">newer commits</span></dd>'
    ) in page(client, older.path)
    # one that is no longer the pull request's (a force-push since): GitHub shows it anyway
    gone = make_run(me, head_sha_at_request=GONE)
    assert (
        f"<dt>Commit at start</dt><dd>{on_github(GONE, TRIO)} "
        '<span class="tag">newer commits</span></dd>'
    ) in page(client, gone.path)


def test_the_run_page_reads_the_commits_only_once_the_pull_request_has_moved_on(
    client, me, use_gateway
):
    first = earlier()
    spy = use_gateway(Spy(get_gateway()))
    page(client, make_run(me).path)
    assert spy.count("pull_commits") == 0  # the head is known to be the pull request's
    page(client, make_run(me, head_sha_at_request=first).path)
    assert spy.count("pull_commits") == 1


@pytest.mark.parametrize(
    ("recorded", "link"),
    [
        # 10 digits, as a strategy records them, of the pull request's head now: made full
        (SHA[:10], here(SHA, TRIO_PATH, "trio")),
        # 10 digits of a commit nothing here knows: GitHub finds it by those
        (ELSEWHERE[:10], on_github(ELSEWHERE[:10], TRIO, ELSEWHERE[:7])),
        # all 40, as the generic result contract has them
        (ELSEWHERE, on_github(ELSEWHERE, TRIO)),
    ],
)
def test_the_run_page_links_a_tested_commit_newer_than_the_one_asked_for(
    client, me, recorded, link
):
    run = make_run(
        me,
        head_sha_at_request=earlier(),  # the pull request has moved on since the test began
        state="completed",
        conclusion="success",
        results_state="stored",
        verdict="works",
        tested=[{"repo": TRIO, "sha": recorded}],
    )
    html = page(client, run.path)
    started = here(earlier(), TRIO_PATH, "trio")
    assert f"Tested {link}, which is newer than {started}, the commit" in html
