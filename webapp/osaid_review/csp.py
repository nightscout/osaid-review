"""A Content-Security-Policy for every page that does not set its own.

Pull request descriptions and comments are GitHub's rendering of what strangers wrote. The
sanitiser keeps scripts, styles and outside addresses out of them; this header is the second
line, so that if anything got past it the browser would still run no script and load nothing
from another host. Images and videos come through the app's own media proxy, so `'self'` covers
them. Sign-in posts a form that GitHub's address answers, hence that one outside form target.

The media proxy and a run's report set stricter policies of their own, which are kept. The MCP
consent page sets this policy with one more form target, `policy(form_action=...)`: its form's
answer redirects to the connecting app's own address, and browsers hold a form's redirects to
form-action too.
"""

from collections.abc import Callable

from django.http import HttpRequest, HttpResponse

FORM_ACTION = ("'self'", "https://github.com")


def policy(form_action: tuple[str, ...] = ()) -> str:
    """The policy, with `form_action` added to the form targets it allows."""
    return "; ".join(
        [
            "default-src 'self'",
            "img-src 'self'",
            "media-src 'self'",
            "object-src 'none'",
            "base-uri 'none'",
            "form-action " + " ".join((*FORM_ACTION, *form_action)),
            "frame-ancestors 'none'",
        ]
    )


POLICY = policy()


class ContentSecurityPolicyMiddleware:
    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        response = self.get_response(request)
        if "Content-Security-Policy" not in response:
            response["Content-Security-Policy"] = POLICY
        return response
