from django.http import HttpRequest, HttpResponse
from django.views.decorators.http import require_safe


@require_safe
def healthz(request: HttpRequest) -> HttpResponse:
    """Liveness for the platform: no database, no session, no sign-in."""
    return HttpResponse("ok", content_type="text/plain")
