"""Every error the API gives has the same shape as the gate's and the writes' refusals:
{"detail": sentence, "code": word}, and for a request that is not what the endpoint takes, the
fields that are wrong under "errors"."""

from rest_framework.exceptions import ValidationError
from rest_framework.views import exception_handler

INVALID = "The request is not what this endpoint takes."


def handle(exc, context):
    response = exception_handler(exc, context)
    if response is None:
        return None
    if isinstance(exc, ValidationError):
        errors = response.data if isinstance(response.data, dict) else {"": response.data}
        response.data = {"detail": INVALID, "code": "invalid", "errors": errors}
        return response
    if isinstance(response.data, dict) and "code" not in response.data:
        missing = "not_found" if response.status_code == 404 else ""  # Django's own Http404
        codes = exc.get_codes() if hasattr(exc, "get_codes") else missing
        response.data["code"] = codes if isinstance(codes, str) else "error"
    return response
