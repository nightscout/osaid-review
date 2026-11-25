from collections.abc import Callable

from django.http import HttpRequest, HttpResponse

from .paths import SIGN_IN_PREFIX, is_always_open


class GateMiddleware:
    """Lets only signed-in people through. Real sign-in arrives in milestone 3.

    Until then nobody can sign in outside local mode, so everything but the open paths is
    refused: closed, not open, is the safe way to be unfinished.
    """

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        if (
            is_always_open(request.path)
            or request.path.startswith(SIGN_IN_PREFIX)
            or request.user.is_authenticated
        ):
            return self.get_response(request)
        return HttpResponse("Sign-in is not available yet.", status=403, content_type="text/plain")
