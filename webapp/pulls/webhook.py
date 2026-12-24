"""Where GitHub tells the app that a pull request or its checks changed: the webhook of the App
that reads pull requests (docs/deployment.md, "GitHub's webhook").

GitHub cannot sign in, so the address is open (accounts.paths) and the signature is what lets a
delivery in. A delivery is only a hint: its event is saved and pulls.events reads the repository
from GitHub again, so nothing else in it is kept, shown or logged. Without
settings.GITHUB_WEBHOOK_SECRET the address answers 404 and the timers do all the work.
"""

import hashlib
import hmac
import json

from django.conf import settings
from django.http import HttpRequest, HttpResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from osaid_review import timing

from . import events

MAX_DELIVERY = 64  # GitHub's are 36 (a GUID)


def signed(secret: str, body: bytes, signature: str) -> bool:
    """Whether `signature` (X-Hub-Signature-256) is GitHub's for `body`."""
    wanted = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(wanted.encode(), signature.encode())


def _answer(text: str, status: int) -> HttpResponse:
    return HttpResponse(text, status=status, content_type="text/plain")


@csrf_exempt
@require_POST
def receive(request: HttpRequest) -> HttpResponse:
    """Save the event and answer: GitHub waits 10 seconds at most, so the reading comes after."""
    secret = settings.GITHUB_WEBHOOK_SECRET
    if not secret:
        return _answer("Not found.", 404)
    body = request.body
    if not signed(secret, body, request.headers.get("X-Hub-Signature-256", "")):
        return _answer("The signature does not match.", 403)
    # An App's settings page does not say which of the two forms GitHub sends
    form = request.content_type == "application/x-www-form-urlencoded"
    try:
        payload = json.loads(request.POST.get("payload", "") if form else body)
    except ValueError:
        payload = None
    if not isinstance(payload, dict):
        return _answer("Not a webhook's JSON.", 400)
    event = request.headers.get("X-GitHub-Event", "")
    if event == "ping":
        return _answer("pong", 200)
    delivery = request.headers.get("X-GitHub-Delivery", "")
    if not 0 < len(delivery) <= MAX_DELIVERY:
        return _answer("No X-GitHub-Delivery.", 400)
    outcome = events.save(delivery, event, payload)
    timing.note(outcome=outcome)
    if outcome == events.SAVED:
        events.wake()
        return _answer(outcome, 202)
    return _answer(outcome, 200)
