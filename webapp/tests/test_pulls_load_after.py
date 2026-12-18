"""A failing check's steps, errors and log, which wait on GitHub, are left out of the first draw
of the side rail and the Checks tab and fetched by the browser after it (pulls.rail,
pulls.checks_view, pr_views.rail_checks and check_detail)."""

import pytest
from django.core.cache import cache

from pulls import rail
from pulls.checks import FAILED, summarise
from pulls.models import PullRequest, Repository
from pulls.prdata import PullData
from tests.pulls_helpers import Spy, body, hand_gateway

REPO, NUMBER = "jwoglom/TandemKit", 9004
HAND = f"/pr/{REPO}/{NUMBER}/"
DETAIL_READS = ("job_steps", "job_log", "check_annotations")


@pytest.fixture
def spy(use_gateway):
    cache.clear()
    return use_gateway(Spy(hand_gateway()))


@pytest.fixture
def keeping(settings):
    settings.LOCAL_MODE = None  # the real (caching) behaviour
    return settings


@pytest.fixture
def deferring(monkeypatch):
    """Pages leave the details for later, as a deployment's do."""
    monkeypatch.setattr(PullData, "defers", property(lambda self: True))


def pull_of(spy) -> PullRequest:
    info = spy.inner.get_pull(REPO, NUMBER)
    return PullRequest(repository=Repository(full_name=REPO), number=NUMBER, head_sha=info.head_sha)


def detail_calls(spy) -> int:
    return sum(spy.count(name) for name in DETAIL_READS)


def failed_job(data: PullData) -> int:
    summary = summarise(data.head_checks())
    return next(item.run.id for item in summary.items if item.outcome == FAILED and item.run)


def test_a_read_not_kept_is_left_for_later_and_not_remembered(spy, keeping):
    data = PullData(pull_of(spy), spy)
    job = failed_job(data)
    with data.cached_only():
        assert data.steps(job, finished=True) is None
    assert data.deferred == 1 and spy.count("job_steps") == 0
    # Left for later is not an answer: the same request may still read it
    assert data.steps(job, finished=True) is not None
    assert spy.count("job_steps") == 1
    # ...and once read it is kept, so the next page draws it without asking GitHub
    later = PullData(pull_of(spy), spy)
    with later.cached_only():
        assert later.steps(job, finished=True) is not None
    assert later.deferred == 0 and spy.count("job_steps") == 1


def test_the_rail_lists_failing_checks_as_loading_without_asking_github(spy, keeping):
    data = PullData(pull_of(spy), spy)
    summary = summarise(data.head_checks())
    spy.reset()
    built = rail.build(data, summary, defer=True)
    assert built.pending and detail_calls(spy) == 0
    failed = [row for row in built.attention if row.item.outcome == FAILED]
    assert failed and all(row.pending and not row.errors for row in failed)
    assert all(not row.pending for row in built.attention if row.item.outcome != FAILED)


def test_once_read_the_rail_draws_the_details_at_once(spy, keeping):
    full = rail.build(
        PullData(pull_of(spy), spy), summarise(PullData(pull_of(spy), spy).head_checks())
    )
    spy.reset()
    data = PullData(pull_of(spy), spy)
    again = rail.build(data, summarise(data.head_checks()), defer=True)
    assert not again.pending and detail_calls(spy) == 0
    assert again == full


def test_the_overview_asks_for_the_checks_box_after_it_is_drawn(local_client, spy, deferring):
    page = body(local_client.get(HAND))
    box = page.split('aria-labelledby="checks-title"')[1].split("</section>")[0]
    assert f'data-load-after="{HAND}rail-checks/"' in page
    assert "Loading why it failed…" in box
    assert "Failed at “Run SwiftLint”" not in box
    assert detail_calls(spy) == 0

    response = local_client.get(HAND + "rail-checks/")
    assert response.status_code == 200
    fragment = body(response).strip()
    assert fragment.startswith('<section class="rail-box" aria-labelledby="checks-title">')
    assert (
        "Failed at “Run SwiftLint”</span>" in fragment and "<summary>2 errors</summary>" in fragment
    )
    assert "data-load-after" not in fragment and "Loading" not in fragment
    assert detail_calls(spy) > 0


def test_the_checks_tab_asks_for_the_open_check_after_it_is_drawn(local_client, spy, deferring):
    page = body(local_client.get(HAND + "checks/"))
    section = page.split('<section class="check-detail')[1].split("</section>")[0]
    assert f'data-load-after="{HAND}checks/detail/"' in page
    assert "Loading this check's steps and log from GitHub…" in section
    assert '<ol class="steps">' not in section
    assert detail_calls(spy) == 0

    response = local_client.get(HAND + "checks/detail/")
    assert response.status_code == 200
    fragment = body(response).strip()
    assert fragment.startswith('<section class="check-detail stack"')
    assert '<ol class="steps">' in fragment and "Loading" not in fragment


def test_the_open_check_address_keeps_the_tabs_commit_and_check(local_client, spy, deferring):
    page = body(local_client.get(HAND + "checks/?check=nope"))
    assert f'data-load-after="{HAND}checks/detail/?check=nope"' in page


def test_without_deferring_everything_is_drawn_at_once_as_before(local_client, spy):
    page = body(local_client.get(HAND))
    assert "data-load-after" not in page
    assert "Failed at “Run SwiftLint”</span>" in page


def test_the_parts_answer_404_for_what_is_not_there(local_client, spy):
    assert local_client.get("/pr/jwoglom/TandemKit/1/rail-checks/").status_code == 404
    assert local_client.get("/pr/jwoglom/TandemKit/1/checks/detail/").status_code == 404
