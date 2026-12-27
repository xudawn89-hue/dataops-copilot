"""Lightweight beta gate and in-process rate limiting.

These are MVP guardrails, not a replacement for a real auth gateway. For a
public deployment, put this API behind Cloudflare / an API gateway as well.
"""
from __future__ import annotations

import time
from collections import defaultdict, deque
from threading import Lock
from typing import Deque

from fastapi import Header, HTTPException, Request

from . import config


def require_access(
    x_access_code: str | None = Header(default=None, alias="X-Access-Code"),
) -> None:
    """If BETA_ACCESS_CODE is configured, require it on business endpoints."""
    if not config.BETA_ACCESS_CODE:
        return
    if x_access_code != config.BETA_ACCESS_CODE:
        raise HTTPException(status_code=401, detail="invalid or missing X-Access-Code")


class SlidingWindowLimiter:
    def __init__(self) -> None:
        self._events: dict[str, Deque[float]] = defaultdict(deque)
        self._lock = Lock()

    def allow(self, key: str, limit: int, window_seconds: int) -> tuple[bool, int]:
        if limit <= 0:
            return True, 0
        now = time.monotonic()
        with self._lock:
            bucket = self._events[key]
            cutoff = now - window_seconds
            while bucket and bucket[0] < cutoff:
                bucket.popleft()
            if len(bucket) >= limit:
                retry_after = max(1, int(window_seconds - (now - bucket[0])))
                return False, retry_after
            bucket.append(now)
            return True, 0


limiter = SlidingWindowLimiter()


def _client_ip(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for", "")
    if forwarded:
        return forwarded.split(",")[0].strip()
    if request.client:
        return request.client.host
    return "unknown"


def _enforce(request: Request, bucket: str, limit: int) -> None:
    if not config.RATE_LIMIT_ENABLED:
        return
    ok, retry_after = limiter.allow(
        f"{bucket}:{_client_ip(request)}",
        limit,
        config.RATE_LIMIT_WINDOW_SECONDS,
    )
    if not ok:
        raise HTTPException(
            status_code=429,
            detail=f"rate limit exceeded; retry after {retry_after}s",
            headers={"Retry-After": str(retry_after)},
        )


def upload_rate_limit(request: Request) -> None:
    _enforce(request, "upload", config.RATE_LIMIT_UPLOADS_PER_HOUR)


def run_rate_limit(request: Request) -> None:
    _enforce(request, "run", config.RATE_LIMIT_RUNS_PER_HOUR)
