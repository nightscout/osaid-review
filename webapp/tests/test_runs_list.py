"""The list of every run (`/runs/`) and the places the pull request pages show a run."""

import re
from datetime import timedelta

import pytest
from django.utils import timezone

from runs.templatetags.run_tags import took
from tests.follow_helpers import make_pull, scripted, snapshot
from tests.follow_helpers import make_run as saved_run
from tests.pulls_helpers import WITH_SECOND_STRATEGY, body


@pytest.fixture
def me(client, gateway, django_user_model):
    user = django_user_model.objects.create(username="someone")
    client.force_login(user)
    return user


@pytest.fixture(autouse=True)
def pair():
    with scripted() as both:
        yield both


def make_run(*args, **kwargs):
    """A run whose answer is fresh, so a page that lists it does not ask its driver."""
    kwargs.setdefault("synced_at", timezone.now())
    return saved_run(*args, **kwargs)


def ids(html: str) -> list[int]:
    """The run numbers in the table, in order."""
    return [
        int(n) for n in re.findall(r'<td><a href="/runs/\d+/" class="mono">#(\d+)</a></td>', html)
    ]


def make_runs(user, other):
    """Five runs of different kinds, oldest first."""
    pull = make_pull()
    rows = [
        make_run(user, pull, state="completed", conclusion="success", verdict="works"),
        make_run(other, pull, state="completed", conclusion="failure"),
        make_run(user, pull, state="completed", conclusion="cancelled"),
        make_run(other, pull, state="in_progress"),
        make_run(user, pull, state="start_failed", failure_reason="GitHub answered 422."),
    ]
    for age, run in enumerate(rows):
        run.__class__.objects.filter(pk=run.pk).update(
            created_at=timezone.now() - timedelta(hours=10 - age)
        )
    return rows


# ---------------------------------------------------------------- the table


def test_every_run_newest_first_with_the_columns_of_the_design(client, me, django_user_model):
    other = django_user_model.objects.create(username="colleague")
    done, failed, cancelled, running, refused = make_runs(me, other)
    html = body(client.get("/runs/"))
    assert ids(html) == [refused.pk, running.pk, cancelled.pk, failed.pk, done.pk]
    head = re.search(r"<thead>.*?</thead>", html, re.S).group(0)
    assert re.findall(r'scope="col">([^<]+)<', head) == [
        "Run",
        "Pull request",
        "Strategy",
        "Started",
        "Took",
        "State",
        "Verdict",
    ]
    assert f">{done.title}</a>" in html
    assert (
        '<span class="muted mono"><span title="nightscout/Trio">nightscout/Trio</span> #9001</span>'
        in html
    )
    assert "Trio · Simulator test" in html
    assert 'class="stamp stamp-works"' in html  # the verdict of the finished one
    assert html.count("stamp-none") == 3  # failed, cancelled and could-not-start: no verdict
    assert f'href="/runs/{done.pk}/"' in html


def test_the_verdict_cell_is_empty_while_a_run_is_active(client, me):
    make_run(me, state="in_progress")
    html = body(client.get("/runs/"))
    assert "stamp" not in html and ">Running<" in html


def test_a_strategy_with_no_verdicts_says_so_in_the_cell(client, me):
    make_run(
        me,
        state="completed",
        conclusion="success",
        strategy_snapshot=snapshot(provides=["report"]),
    )
    html = body(client.get("/runs/"))
    assert "This strategy produces a report, not a verdict." in html and "stamp" not in html


def test_took_is_how_long_it_ran():
    assert [took(s) for s in (None, "", 0, 48, 60, 19 * 60, 3599, 68 * 60, 3600, 7500)] == [
        "",
        "",
        "0 s",
        "48 s",
        "1 min",
        "19 min",
        "59 min",
        "1 h 08 min",
        "1 h 00 min",
        "2 h 05 min",
    ]


def test_took_is_shown_for_a_finished_run_only(client, me):
    start = timezone.now() - timedelta(hours=3)
    make_run(
        me,
        state="completed",
        conclusion="success",
        started_at=start,
        completed_at=start + timedelta(minutes=68),
    )
    make_run(me, make_pull(number=9180), state="in_progress", started_at=start)
    html = body(client.get("/runs/"))
    assert html.count("1 h 08 min") == 1


def test_an_empty_list_says_so(client, me):
    assert "No tests have been started yet." in body(client.get("/runs/"))


# ---------------------------------------------------------------- filters


def test_my_runs_and_everyones(client, me, django_user_model):
    other = django_user_model.objects.create(username="colleague")
    done, failed, cancelled, running, refused = make_runs(me, other)
    html = body(client.get("/runs/?who=mine"))
    assert ids(html) == [refused.pk, cancelled.pk, done.pk]
    assert '<option value="mine" selected>My runs</option>' in html
    assert ids(body(client.get("/runs/?who="))) == [
        refused.pk,
        running.pk,
        cancelled.pk,
        failed.pk,
        done.pk,
    ]


def test_state_filters_are_defined_on_state_and_conclusion(client, me, django_user_model):
    other = django_user_model.objects.create(username="colleague")
    done, failed, cancelled, running, refused = make_runs(me, other)

    def listed(state):
        return set(ids(body(client.get(f"/runs/?state={state}"))))

    assert listed("active") == {running.pk}
    assert listed("finished") == {done.pk}
    assert listed("failed") == {failed.pk, refused.pk}
    assert listed("cancelled") == {cancelled.pk}
    assert listed("any") == {done.pk, failed.pk, cancelled.pk, running.pk, refused.pk}
    assert listed("nonsense") == listed("any")


def test_project_and_strategy_filters(client, me, use_registry):
    use_registry(WITH_SECOND_STRATEGY)
    pull = make_pull()
    trio = make_run(me, pull)
    loop = make_run(me, pull, project_key="loop", strategy_key="check")
    other_strategy = make_run(me, pull, strategy_key="quick")
    assert set(ids(body(client.get("/runs/?project=trio")))) == {trio.pk, other_strategy.pk}
    assert set(ids(body(client.get("/runs/?project=trio/simulator")))) == {trio.pk}
    assert set(ids(body(client.get("/runs/?project=loop")))) == {loop.pk}
    html = body(client.get("/runs/?project=trio/simulator"))
    assert '<option value="trio/simulator" selected>Trio · Simulator test</option>' in html
    assert "Loop · Build check" in html  # every strategy of the registry can be chosen


def test_filters_combine_and_say_when_nothing_matches(client, me, django_user_model):
    other = django_user_model.objects.create(username="colleague")
    *_, refused = make_runs(me, other)
    assert ids(body(client.get("/runs/?who=mine&state=failed"))) == [refused.pk]
    html = body(client.get("/runs/?who=mine&state=active"))
    assert "No runs match." in html and 'href="/runs/"' in html


def test_the_filter_form_needs_no_script(client, me):
    html = body(client.get("/runs/"))
    assert 'method="get" data-autosubmit' in html and "<noscript><button" in html


# ---------------------------------------------------------------- paging


def test_fifty_runs_to_a_page(client, me):
    pull = make_pull()
    for _ in range(55):
        make_run(me, pull, state="completed", conclusion="success")
    first = body(client.get("/runs/"))
    assert len(ids(first)) == 50 and "Page 1 of 2" in first
    assert 'href="?page=2"' in first and "Newer" not in first
    second = body(client.get("/runs/?page=2"))
    assert len(ids(second)) == 5 and "Page 2 of 2" in second
    assert not set(ids(first)) & set(ids(second))
    assert client.get("/runs/?page=999").status_code == 200  # the last page, not an error


def test_paging_keeps_the_filters(client, me):
    pull = make_pull()
    for _ in range(55):
        make_run(me, pull, state="completed", conclusion="success")
    html = body(client.get("/runs/?who=mine&state=finished"))
    assert 'href="?who=mine&amp;state=finished&amp;page=2"' in html


def test_the_list_is_read_only(client, me):
    run = make_run(me)
    assert client.post("/runs/").status_code == 405
    assert client.delete(f"/runs/{run.pk}/").status_code == 405


# ---------------------------------------------------------------- retired strategies


def test_a_retired_strategy_is_marked_wherever_its_name_is_shown(client, me):
    pull = make_pull()
    gone = make_run(
        me,
        pull,
        strategy_key="smoke",
        strategy_snapshot=snapshot(label="Smoke test"),
        state="completed",
        conclusion="success",
    )
    live = make_run(me, pull)
    for path in ("/runs/", gone.path, f"{pull.path}testing/"):
        html = body(client.get(path))
        # the pull request's tab names the strategy by its label alone, the run page in its title
        name = {"/runs/": "Trio · Smoke test", gone.path: "Smoke test of"}.get(path, "Smoke test")
        assert name in html and '<span class="tag">retired</span>' in html, path
    runs_page = body(client.get("/runs/"))
    assert runs_page.count("retired") == 2  # the run's row and the filter's option
    live_page = body(client.get(live.path))
    assert "retired" not in live_page
    assert '<option value="trio/smoke">Trio · Smoke test (retired)</option>' in runs_page


def test_the_pull_request_lists_use_the_state_and_verdict_partials(client, me):
    pull = make_pull()
    make_run(me, pull, state="completed", conclusion="success", verdict="works")
    html = body(client.get("/?project=trio"))
    assert "stamp stamp-works" in html and not re.search(r'class="chip[ "]', html)
    make_run(me, pull, state="in_progress")
    html = body(client.get("/?project=trio"))
    assert 'data-run-state="in_progress"' in html
    table = body(client.get(pull.path))
    assert "state-in_progress" in table and "stamp-works" in table
