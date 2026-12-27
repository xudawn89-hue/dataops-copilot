import pytest
from fastapi import HTTPException

from app import config
from app.security import SlidingWindowLimiter, require_access


def test_beta_access_gate(monkeypatch):
    monkeypatch.setattr(config, "BETA_ACCESS_CODE", "secret-code")
    with pytest.raises(HTTPException) as exc:
        require_access(None)
    assert exc.value.status_code == 401
    assert require_access("secret-code") is None


def test_sliding_window_limiter():
    limiter = SlidingWindowLimiter()
    assert limiter.allow("k", limit=2, window_seconds=60)[0] is True
    assert limiter.allow("k", limit=2, window_seconds=60)[0] is True
    ok, retry_after = limiter.allow("k", limit=2, window_seconds=60)
    assert ok is False
    assert retry_after >= 1
