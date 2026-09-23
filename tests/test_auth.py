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
    assert login(client, "person@example.com").status_code == 200
    assert login(client, "person").status_code == 200


def test_login_rejects_invalid_credentials(client):
    register(client)
    response = login(client, password="wrong-password")
    assert response.status_code == 401
    assert response.json()["detail"] == "Incorrect email or password"


def test_protected_me_requires_authentication(client):
    assert client.get("/api/v1/auth/me").status_code == 401
    assert client.get("/api/v1/auth/me", headers={"Authorization": "Bearer invalid"}).status_code == 401


def test_protected_me_accepts_valid_access_token(client):
    register(client)
    token = login(client).json()["access_token"]
    response = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 200
    assert response.json()["email"] == "person@example.com"
