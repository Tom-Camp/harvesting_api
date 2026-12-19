"""Rate limits for routes that are costly, send email or check passwords.

State is held in memory, which is enough for the single uvicorn process the API runs as: a restart clears it, and
running several workers would multiply every limit. Move it to a shared store before scaling out.
"""

import ipaddress
import math
import time
from collections import deque
from dataclasses import dataclass

import structlog
from fastapi import Depends, HTTPException, Request, status

from app.auth.dependencies import require_active_user
from app.models.user import User
from app.utils.config import settings

logger = structlog.get_logger()

_MINUTE = 60
_HOUR = 60 * _MINUTE


def _too_many_requests(retry_after: float) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        detail="Too many requests. Please try again later.",
        headers={"Retry-After": str(max(1, math.ceil(retry_after)))},
    )


class RateLimiter:
    """Allows ``limit`` requests per key in any ``window`` seconds. Rejected requests don't count."""

    def __init__(self, scope: str, limit: int, window: float) -> None:
        self.scope = scope
        self.limit = limit
        self.window = window
        self._hits: dict[str, deque[float]] = {}
        self._next_sweep = 0.0

    def check(self, key: str) -> None:
        """Count a request, or raise a 429 if the key has used up its limit."""
        if not settings.rate_limit_enabled:
            return
        now = time.monotonic()
        self._sweep(now)
        hits = self._hits.setdefault(key, deque())
        while hits and hits[0] <= now - self.window:
            hits.popleft()
        if len(hits) >= self.limit:
            logger.warning("rate_limited", scope=self.scope)
            raise _too_many_requests(hits[0] + self.window - now)
        hits.append(now)

    def reset(self) -> None:
        self._hits.clear()

    def _sweep(self, now: float) -> None:
        """Drop idle keys, at most once per window, so that memory doesn't grow with every key ever seen."""
        if now < self._next_sweep:
            return
        self._next_sweep = now + self.window
        self._hits = {key: hits for key, hits in self._hits.items() if hits and hits[-1] > now - self.window}


@dataclass
class _Failures:
    count: int = 0
    last: float = 0.0
    locked_until: float = 0.0


class LoginBackoff:
    """Locks an account's login for a growing time after repeated failures, whichever IPs they come from.

    Unknown emails are treated like registered ones, so a lock doesn't reveal that an account exists. The lock is
    capped because anyone who knows an email can trigger it.
    """

    def __init__(self, free_attempts: int, base_lock: float, max_lock: float, forget_after: float) -> None:
        self.free_attempts = free_attempts
        self.base_lock = base_lock
        self.max_lock = max_lock
        self.forget_after = forget_after
        self._failures: dict[str, _Failures] = {}
        self._next_sweep = 0.0

    def attempt(self, email: str) -> None:
        """Count an attempt as failed until ``clear`` is called, or raise a 429 if the account is locked.

        Counting before the password is checked stops parallel requests from getting extra guesses.
        """
        if not settings.rate_limit_enabled:
            return
        now = time.monotonic()
        self._sweep(now)
        failures = self._failures.setdefault(email.lower(), _Failures())
        if failures.locked_until > now:
            logger.warning("rate_limited", scope="login_account")
            raise _too_many_requests(failures.locked_until - now)
        if now - failures.last > self.forget_after:
            failures.count = 0
        failures.count += 1
        failures.last = now
        excess = failures.count - self.free_attempts
        if excess >= 0:
            # The exponent is capped because a huge one overflows a float.
            failures.locked_until = now + min(self.base_lock * 2 ** min(excess, 30), self.max_lock)

    def clear(self, email: str) -> None:
        self._failures.pop(email.lower(), None)

    def reset(self) -> None:
        self._failures.clear()

    def _sweep(self, now: float) -> None:
        if now < self._next_sweep:
            return
        self._next_sweep = now + self.forget_after
        self._failures = {
            email: failures
            for email, failures in self._failures.items()
            if now - failures.last <= self.forget_after
        }


def client_key(request: Request) -> str:
    """The client's IP, or its /64 network for IPv6, where one client usually controls a whole /64.

    Uvicorn sets ``request.client`` from X-Forwarded-For, but only for connections from FORWARDED_ALLOW_IPS
    (default 127.0.0.1). Don't read the header here: clients can put anything in it.
    """
    host = request.client.host if request.client else "unknown"
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return host
    if isinstance(address, ipaddress.IPv6Address):
        if address.ipv4_mapped:
            return str(address.ipv4_mapped)
        return str(ipaddress.ip_network((int(address), 64), strict=False))
    return host


class LimitByIP:
    """Route dependency: applies a limiter to the client's IP."""

    def __init__(self, limiter: RateLimiter) -> None:
        self.limiter = limiter

    async def __call__(self, request: Request) -> None:
        self.limiter.check(client_key(request))


class LimitByUser:
    """Route dependency: applies a limiter to the signed-in user."""

    def __init__(self, limiter: RateLimiter) -> None:
        self.limiter = limiter

    async def __call__(self, user: User = Depends(require_active_user)) -> None:
        self.limiter.check(str(user.id))


# Per IP. These leave room for several people behind one address.
login_limiter = RateLimiter("login", limit=30, window=_MINUTE)
register_limiter = RateLimiter("register", limit=20, window=_HOUR)
forgot_password_limiter = RateLimiter("forgot_password", limit=20, window=_HOUR)
reset_password_limiter = RateLimiter("reset_password", limit=20, window=_HOUR)

# Per target email, so that nobody's inbox can be flooded from many IPs.
forgot_password_email_limiter = RateLimiter("forgot_password_email", limit=5, window=_HOUR)

# Per user.
care_limiter = RateLimiter("care", limit=20, window=_HOUR)
create_plant_limiter = RateLimiter("create_plant", limit=60, window=_HOUR)
feedback_limiter = RateLimiter("feedback", limit=10, window=_HOUR)
garden_invite_limiter = RateLimiter("garden_invite", limit=20, window=_HOUR)
site_invite_limiter = RateLimiter("site_invite", limit=50, window=_HOUR)

login_backoff = LoginBackoff(free_attempts=5, base_lock=_MINUTE, max_lock=15 * _MINUTE, forget_after=_HOUR)


def reset_all() -> None:
    """Forget all counts. For tests."""
    for value in globals().values():
        if isinstance(value, RateLimiter | LoginBackoff):
            value.reset()
