import re
import time
import uuid
from collections.abc import Awaitable, Callable

import structlog
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response

logger = structlog.get_logger()

# Matches on the raw path rather than the matched route, so it also covers requests that fail before routing.
# The prefix may repeat, so that a malformed /invitations/invitations/{token} doesn't leave the token visible.
_INVITATION_TOKEN = re.compile(r"((?:/+invitations)+/+)[^/]+", re.IGNORECASE)


def redact_path(path: str) -> str:
    """Hide invitation tokens, which grant access to whoever holds them, from a path that will be logged."""
    return _INVITATION_TOKEN.sub(r"\1[redacted]", path)


class RequestLoggingMiddleware(BaseHTTPMiddleware):
    async def dispatch(
        self,
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        structlog.contextvars.clear_contextvars()
        structlog.contextvars.bind_contextvars(
            request_id=str(uuid.uuid4()),
            method=request.method,
            path=redact_path(request.url.path),
        )

        start = time.perf_counter()
        response = await call_next(request)
        duration_ms = round((time.perf_counter() - start) * 1000, 2)

        logger.info(
            "request_handled",
            status_code=response.status_code,
            duration_ms=duration_ms,
        )
        return response
