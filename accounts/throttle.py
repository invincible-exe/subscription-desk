"""Brute-force protection for the sign-in form.

Failed attempts are counted twice over: once per client IP and once per
account name. The IP counter stops a password spray aimed at many accounts
from one place; the account counter stops a dictionary attack aimed at one
account from many places. Neither needs new infrastructure - counters live
in Django's cache with a TTL, so a lockout always clears itself even if
nobody intervenes.

The counters are per-process with the default locmem cache. For a
multi-worker deployment configure a shared cache (Redis, Memcached or the
database cache) in ``CACHES``; the code below only uses the standard API.
"""
import time

from django.conf import settings
from django.core.cache import cache

from audit.utils import client_ip

CACHE_PREFIX = "login-fail"
ANONYMOUS_IP = "unknown"


def _keys(request, username) -> list[str]:
    keys = []
    ip = client_ip(request) if request is not None else None
    keys.append(f"{CACHE_PREFIX}:ip:{ip or ANONYMOUS_IP}")
    name = (username or "").strip().lower()
    if name:
        keys.append(f"{CACHE_PREFIX}:user:{name}")
    return keys


def _window() -> int:
    return max(settings.LOGIN_LOCKOUT_SECONDS, 1)


def _limit() -> int:
    return max(settings.LOGIN_MAX_FAILURES, 1)


def _now() -> float:
    return time.time()


def record_failure(request, username) -> int:
    """Count one failed attempt; returns failures inside the window.

    The window is anchored to the *first* failure, so retrying while locked
    out cannot push the lockout further away.
    """
    window = _window()
    total = 0
    for key in _keys(request, username):
        state = cache.get(key)
        if not isinstance(state, dict) or state.get("expires", 0) <= _now():
            state = {"count": 0, "expires": _now() + window}
        state["count"] += 1
        cache.set(key, state, timeout=window)
        total = max(total, state["count"])
    return total


def lockout_remaining(request, username) -> int:
    """Seconds left before this attempt is allowed again; 0 means allowed."""
    if request is None:
        return 0
    limit = _limit()
    remaining = 0
    for key in _keys(request, username):
        state = cache.get(key)
        if not isinstance(state, dict) or state.get("expires", 0) <= _now():
            continue
        if state.get("count", 0) >= limit:
            remaining = max(remaining, int(state["expires"] - _now()) + 1)
    return remaining


def clear(request, username) -> None:
    """Forget the counters - called after a successful sign-in."""
    for key in _keys(request, username):
        cache.delete(key)


def lockout_message(seconds: int) -> str:
    minutes = max(1, -(-seconds // 60))  # ceil
    noun = "minute" if minutes == 1 else "minutes"
    return (
        f"Too many failed sign-in attempts. Try again in {minutes} {noun}, "
        f"or reset your password if you have forgotten it."
    )
