import pytest
from fastapi import HTTPException

from app.core.rate_limit import InProcessRateLimiter


def test_action_limit_applies_independently_to_user_and_ip():
    limiter = InProcessRateLimiter()
    kwargs = {"action": "like", "limit": 2, "window_seconds": 60}

    limiter.check(user_id=1, client_ip="192.0.2.1", **kwargs)
    limiter.check(user_id=1, client_ip="192.0.2.2", **kwargs)
    with pytest.raises(HTTPException) as user_limited:
        limiter.check(user_id=1, client_ip="192.0.2.3", **kwargs)
    assert user_limited.value.status_code == 429

    limiter.check(user_id=2, client_ip="198.51.100.1", **kwargs)
    limiter.check(user_id=3, client_ip="198.51.100.1", **kwargs)
    with pytest.raises(HTTPException) as ip_limited:
        limiter.check(user_id=4, client_ip="198.51.100.1", **kwargs)
    assert ip_limited.value.status_code == 429


def test_expired_buckets_are_removed(monkeypatch):
    import app.core.rate_limit as rate_limit_module

    now = [100.0]
    monkeypatch.setattr(rate_limit_module.time, "monotonic", lambda: now[0])
    limiter = InProcessRateLimiter()
    limiter.check(
        action="comment",
        user_id=1,
        client_ip="192.0.2.1",
        limit=5,
        window_seconds=5,
    )
    assert len(limiter._hits) == 2

    now[0] = 111.0
    limiter.check(
        action="comment",
        user_id=2,
        client_ip="192.0.2.2",
        limit=5,
        window_seconds=5,
    )
    assert len(limiter._hits) == 2
    assert all(key[1] != 1 and key[2] != "192.0.2.1" for key in limiter._hits)


def test_limiter_caps_bucket_growth(monkeypatch):
    import app.core.rate_limit as rate_limit_module

    monkeypatch.setattr(rate_limit_module.time, "monotonic", lambda: 1.0)
    limiter = InProcessRateLimiter(max_buckets=2)
    limiter.check(
        action="save",
        user_id=1,
        client_ip="192.0.2.1",
        limit=10,
        window_seconds=60,
    )

    with pytest.raises(HTTPException) as at_capacity:
        limiter.check(
            action="save",
            user_id=2,
            client_ip="192.0.2.1",
            limit=10,
            window_seconds=60,
        )
    assert at_capacity.value.status_code == 429
    assert len(limiter._hits) == 2


def test_login_limiter_preserves_independent_ip_and_identifier_buckets():
    limiter = InProcessRateLimiter()
    kwargs = {
        "identifier": "Person@example.com",
        "ip_limit": 5,
        "identifier_limit": 2,
        "window_seconds": 60,
    }
    limiter.check_login(client_ip="192.0.2.1", **kwargs)
    limiter.check_login(client_ip="192.0.2.2", **kwargs)
    with pytest.raises(HTTPException):
        limiter.check_login(client_ip="192.0.2.3", **kwargs)

    limiter.check_login(
        identifier="another@example.com",
        client_ip="198.51.100.1",
        ip_limit=2,
        identifier_limit=5,
        window_seconds=60,
    )
    limiter.check_login(
        identifier="third@example.com",
        client_ip="198.51.100.1",
        ip_limit=2,
        identifier_limit=5,
        window_seconds=60,
    )
    with pytest.raises(HTTPException):
        limiter.check_login(
            identifier="fourth@example.com",
            client_ip="198.51.100.1",
            ip_limit=2,
            identifier_limit=5,
            window_seconds=60,
        )
