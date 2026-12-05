"""Asking for an autofill: every check the Autofill button's POST makes, then the row and the
session. The page (autofill.views.start) and the API (api.writes) both ask here, so neither can
start one the other would refuse.

In order: the pull request is read from GitHub now (a saved copy will not do: the agent reads
GitHub at once), the test is one this person may autofill (offer.refusal), a pending autofill of
the same test of the same commit is reused rather than doubled, and the person's daily limit.
GitHubUnavailable passes through, with nothing started. Each new autofill is on record in the
audit log, with the API token it came with, if any.
"""

import socket
from dataclasses import dataclass

from django.http import HttpRequest

from github import get_gateway
from pulls import lookup
from runs.models import AuditEvent

from . import backends, offer, runner
from .models import Autofill

UNREACHABLE = "GitHub could not be reached just now, so nothing was started. Try again in a moment."

CREATED = "created"
PENDING = "pending"  # one like it is under way: that one, and nothing new
REFUSED = "refused"


@dataclass
class Asked:
    """What came of the request. For a refusal, `message` and `status` (503 for an unreachable
    GitHub, 403 for a test this person may not autofill, 429 for the daily limit), and the pull
    request and its resolution so the page can draw the tab again."""

    outcome: str
    pr: object = None
    resolution: object = None
    autofill: Autofill | None = None
    message: str = ""
    status: int = 200


def ask(
    request: HttpRequest, owner: str, repo: str, number: int, project_key: str, strategy_key: str
) -> Asked:
    project_key, strategy_key = str(project_key)[:64], str(strategy_key)[:64]
    resolution, pr = lookup.find(owner, repo, int(number), get_gateway(), force=True)
    if pr.saved_copy:
        return Asked(REFUSED, pr, resolution, message=UNREACHABLE, status=503)
    refused = offer.refusal(request, pr, resolution, project_key, strategy_key)
    if refused:
        return Asked(REFUSED, pr, resolution, message=refused, status=403)
    pending = runner.pending_like(request.user, pr.pk, project_key, strategy_key, pr.head_sha)
    if pending is not None:
        return Asked(PENDING, pr, resolution, autofill=pending)
    used_up = offer.used_up(request.user)
    if used_up:
        return Asked(REFUSED, pr, resolution, message=used_up, status=429)
    member = resolution.member(project_key)
    backend = backends.active()
    autofill = Autofill.objects.create(
        pull=pr,
        project_key=project_key,
        strategy_key=strategy_key,
        repo=pr.repo,
        number=pr.number,
        head_sha=pr.head_sha,
        role=member.role,
        form_repo=member.counts_as,
        requested_by=request.user,
        requested_login=request.user.get_username(),
        backend=backend,
        model=backends.model_for(backend),
        host=socket.gethostname(),
    )
    AuditEvent.objects.create(
        action=AuditEvent.AUTOFILL,
        login=autofill.requested_login,
        project_key=project_key,
        strategy_key=strategy_key,
        pull=pr,
        repo=pr.repo,
        number=pr.number,
        inputs={"autofill": autofill.pk},
        detail="Asked for an autofill.",
        via_token=getattr(request, "api_token", None),
    )
    runner.spawn(autofill)
    return Asked(CREATED, pr, resolution, autofill=autofill, status=201)
