import pytest
from pydantic import ValidationError

from app.core.config import Settings, settings
from app.core.rate_limit import rate_limiter


def register(client, email="person@example.com", username="person", password="correct-password"):
    return client.post(
        "/api/v1/auth/register",
        json={"email": email, "username": username, "password": password},
    )


def login(client, identifier="person@example.com", password="correct-password"):
    return client.post(
        "/api/v1/auth/login",
        data={"username": identifier, "password": password},
    )


def test_registration_succeeds(client):
    response = register(client)
    assert response.status_code == 201
    assert response.json()["username"] == "person"
    assert "hashed_password" not in response.json()


def test_registration_rejects_password_shorter_than_eight_characters(client):
    response = register(client, password="short")
    assert response.status_code == 422


def test_registration_rejects_duplicate_email(client):
    register(client)
    response = register(client, username="different")
    assert response.status_code == 409
    assert response.json()["detail"] == "Email or username already exists"


def test_registration_rejects_duplicate_username(client):
    register(client)
    response = register(client, email="different@example.com")
    assert response.status_code == 409


def test_login_accepts_email_and_username(client):
    register(client)
    email_login = login(client, "person@example.com")
    username_login = login(client, "person")
    assert email_login.status_code == 200
    assert username_login.status_code == 200
    assert email_login.json()["token_type"] == "bearer"
    assert email_login.json()["access_token"]
    assert email_login.json()["refresh_token"]


def test_login_rejects_invalid_credentials(client):
    register(client)
    response = login(client, password="wrong-password")
    assert response.status_code == 401
    assert response.json()["detail"] == "Incorrect email or password"


def test_login_rate_limits_source_ip_across_identifiers(client, monkeypatch):
    rate_limiter.reset()
    monkeypatch.setattr(settings, "rate_limit_login_ip_max", 2)
    monkeypatch.setattr(settings, "rate_limit_login_identifier_max", 10)

    assert login(client, "first@example.com", "wrong-password").status_code == 401
    assert login(client, "second@example.com", "wrong-password").status_code == 401
    limited = login(client, "third@example.com", "wrong-password")

    assert limited.status_code == 429
    rate_limiter.reset()


def test_jwt_secret_rejects_known_placeholder():
    with pytest.raises(ValidationError):
        Settings(jwt_secret="change-this-in-development")


def test_protected_me_requires_authentication(client):
    assert client.get("/api/v1/auth/me").status_code == 401
    assert client.get("/api/v1/auth/me", headers={"Authorization": "Bearer invalid"}).status_code == 401


def test_protected_me_accepts_valid_access_token(client):
    register(client)
    token = login(client).json()["access_token"]
    response = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 200
    assert response.json()["email"] == "person@example.com"


def test_refresh_rotates_refresh_token_and_issues_a_new_access_token(client):
    register(client)
    original_tokens = login(client).json()

    response = client.post(
        "/api/v1/auth/refresh",
        json={"refresh_token": original_tokens["refresh_token"]},
    )

    assert response.status_code == 200
    refreshed_tokens = response.json()
    assert refreshed_tokens["access_token"] != original_tokens["access_token"]
    assert refreshed_tokens["refresh_token"] != original_tokens["refresh_token"]
    assert client.get(
        "/api/v1/auth/me",
        headers={"Authorization": f"Bearer {refreshed_tokens['access_token']}"},
    ).status_code == 200


def test_refresh_rejects_a_replayed_refresh_token(client):
    register(client)
    refresh_token = login(client).json()["refresh_token"]
    assert client.post("/api/v1/auth/refresh", json={"refresh_token": refresh_token}).status_code == 200

    response = client.post("/api/v1/auth/refresh", json={"refresh_token": refresh_token})

    assert response.status_code == 401
    assert response.json()["detail"] == "Invalid or expired refresh token"


def test_refresh_rejects_an_unknown_refresh_token(client):
    response = client.post(
        "/api/v1/auth/refresh",
        json={"refresh_token": "not-a-real-refresh-token"},
    )

    assert response.status_code == 401
    assert response.json()["detail"] == "Invalid or expired refresh token"


def test_refresh_rejects_an_expired_refresh_token(client, monkeypatch):
    monkeypatch.setattr(settings, "refresh_token_expire_days", -1)
    register(client)
    refresh_token = login(client).json()["refresh_token"]

    response = client.post("/api/v1/auth/refresh", json={"refresh_token": refresh_token})

    assert response.status_code == 401
    assert response.json()["detail"] == "Invalid or expired refresh token"


def test_logout_revokes_refresh_and_access_tokens(client):
    register(client)
    tokens = login(client).json()
    headers = {"Authorization": f"Bearer {tokens['access_token']}"}

    response = client.post(
        "/api/v1/auth/logout",
        headers=headers,
        json={"refresh_token": tokens["refresh_token"]},
    )

    assert response.status_code == 204
    assert response.content == b""
    assert client.get("/api/v1/auth/me", headers=headers).status_code == 401
    assert client.post(
        "/api/v1/auth/refresh",
        json={"refresh_token": tokens["refresh_token"]},
    ).status_code == 401


def test_logout_requires_an_access_token(client):
    register(client)
    refresh_token = login(client).json()["refresh_token"]

    response = client.post(
        "/api/v1/auth/logout",
        json={"refresh_token": refresh_token},
    )

    assert response.status_code == 401


def test_logout_requires_a_refresh_token(client):
    register(client)
    access_token = login(client).json()["access_token"]

    response = client.post(
        "/api/v1/auth/logout",
        headers={"Authorization": f"Bearer {access_token}"},
        json={},
    )

    assert response.status_code == 422


def test_refresh_requires_a_non_empty_refresh_token(client):
    response = client.post("/api/v1/auth/refresh", json={"refresh_token": ""})

    assert response.status_code == 422


def test_profile_read_requires_authentication(client):
    assert client.get("/api/v1/profile").status_code == 401


def test_profile_read_returns_the_authenticated_user(client):
    register(client)
    token = login(client).json()["access_token"]

    response = client.get("/api/v1/profile", headers={"Authorization": f"Bearer {token}"})

    assert response.status_code == 200
    assert response.json()["username"] == "person"
    assert response.json()["bio"] is None


def test_profile_update_changes_username_and_bio(client):
    register(client)
    token = login(client).json()["access_token"]

    response = client.patch(
        "/api/v1/profile",
        headers={"Authorization": f"Bearer {token}"},
        json={"username": "new_person", "bio": "Learning in public."},
    )

    assert response.status_code == 200
    assert response.json()["username"] == "new_person"
    assert response.json()["bio"] == "Learning in public."


@pytest.mark.parametrize("payload", [{"username": "ab"}, {"username": "not valid"}, {"bio": "x" * 151}])
def test_profile_update_validates_username_and_bio(client, payload):
    register(client)
    token = login(client).json()["access_token"]

    response = client.patch(
        "/api/v1/profile",
        headers={"Authorization": f"Bearer {token}"},
        json=payload,
    )

    assert response.status_code == 422


def test_profile_update_rejects_duplicate_username(client):
    register(client)
    register(client, email="other@example.com", username="other")
    token = login(client).json()["access_token"]

    response = client.patch(
        "/api/v1/profile",
        headers={"Authorization": f"Bearer {token}"},
        json={"username": "other"},
    )

    assert response.status_code == 409
    assert response.json()["detail"] == "Username already exists"


def test_profile_avatar_upload_returns_avatar_url(client, monkeypatch):
    from app.users import profile_router

    monkeypatch.setattr(profile_router, "upload_object", lambda key, contents, content_type: None)
    register(client)
    token = login(client).json()["access_token"]
    response = client.post(
        "/api/v1/profile/avatar",
        headers={"Authorization": f"Bearer {token}"},
        files={"file": ("avatar.png", b"\x89PNG\r\n\x1a\nvalid-test-payload", "image/png")},
    )
    assert response.status_code == 200
    assert response.json()["avatar_url"].startswith("/api/v1/profile/avatar/avatars/")


def test_profile_avatar_upload_rejects_non_images(client):
    register(client)
    token = login(client).json()["access_token"]
    response = client.post(
        "/api/v1/profile/avatar",
        headers={"Authorization": f"Bearer {token}"},
        files={"file": ("notes.txt", b"not an image", "text/plain")},
    )
    assert response.status_code == 415


def test_avatar_reader_rejects_non_avatar_storage_keys(client, monkeypatch):
    from app.users import profile_router

    reads = []
    monkeypatch.setattr(profile_router, "read_object", lambda key: reads.append(key))
    keys = [
        "uploads/00000000000000000000000000000000/source",
        "posts/1/1/display.webp",
        "defaults/unknown.svg",
        "avatars/../posts/1/1/display.webp",
    ]

    for key in keys:
        response = client.get(f"/api/v1/profile/avatar/{key}")
        assert response.status_code == 404
        assert response.json()["detail"] == "Avatar not found"

    assert reads == []


def test_avatar_reader_accepts_generated_default_avatar_copy_key(client, monkeypatch):
    from io import BytesIO

    from app.users import profile_router

    monkeypatch.setattr(
        profile_router,
        "read_object",
        lambda key: {"Body": BytesIO(b"<svg></svg>"), "ContentType": "text/plain"},
    )
    response = client.get(f"/api/v1/profile/avatar/avatars/{'a' * 32}.svg")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("image/svg+xml")
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.content == b"<svg></svg>"


def test_avatar_upload_rejects_mismatched_image_content(client, monkeypatch):
    from app.users import profile_router

    uploads = []
    monkeypatch.setattr(profile_router, "upload_object", lambda *args: uploads.append(args))
    register(client)
    token = login(client).json()["access_token"]
    response = client.post(
        "/api/v1/profile/avatar",
        headers={"Authorization": f"Bearer {token}"},
        files={"file": ("avatar.png", b"not a PNG", "image/png")},
    )

    assert response.status_code == 415
    assert uploads == []
