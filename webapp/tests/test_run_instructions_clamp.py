"""The run page's "What was asked" card cuts long instructions to about ten lines (app.js does the
cutting); the page itself carries the whole text, and the confirm page, where the person reads what
they are about to start, is not marked for it."""

import re

from runs.models import TestRun
from tests.pulls_helpers import body, post

PR = "/pr/jwoglom/TandemKit/9004/"
BASE = {"project": "trio", "strategy": "simulator"}
STEPS = "\n".join(f"{n}. Open screen {n} and check it reads the value." for n in range(1, 60))
BOX = re.compile(r'<div class="pre run-instructions" id="([^"]+)" data-clamp>(.*?)</div>', re.S)


def test_the_run_page_marks_the_instructions_for_clamping_and_still_carries_all_of_them(
    local_client,
):
    assert len(STEPS) > 2000
    post(local_client, PR + "test/start/", **BASE, f_agent_instructions=STEPS)
    html = body(local_client.get(TestRun.objects.get().path))
    box = BOX.search(html)
    assert box and box.group(2).strip() == STEPS
    assert html.count("data-clamp") == 1


def test_the_confirm_page_shows_the_instructions_unmarked(local_client):
    html = body(post(local_client, PR + "test/", **BASE, f_agent_instructions=STEPS))
    assert "Start this test?" in html and "59. Open screen 59" in html
    assert "data-clamp" not in html


def test_a_run_without_instructions_has_no_box(local_client):
    post(local_client, PR + "test/start/", **BASE)
    html = body(local_client.get(TestRun.objects.get().path))
    assert "run-instructions" not in html
