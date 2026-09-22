# Auth & Token System — Deep Dive

> A complete walkthrough of how PixelBase handles authentication: refresh-token rotation,
> logout with dual-token revocation, protected-route checks, and frontend session handling.

---

## Table of Contents

1. [Big-Picture Overview](#1-big-picture-overview)
2. [Database Layer — What Gets Stored](#2-database-layer--what-gets-stored)
3. [Security Utilities](#3-security-utilities)
4. [Token Issuance at Login / Register](#4-token-issuance-at-login--register)
5. [Refresh-Token Rotation](#5-refresh-token-rotation)
6. [Logout — Revoking Both Tokens](#6-logout--revoking-both-tokens)
7. [Protected-Route Guard (`get_current_user`)](#7-protected-route-guard-get_current_user)
8. [Frontend Session Handling](#8-frontend-session-handling)
9. [End-to-End Flow Diagrams](#9-end-to-end-flow-diagrams)
10. [Why Each Design Decision Was Made](#10-why-each-design-decision-was-made)
11. [Config Reference](#11-config-reference)

---

## 1. Big-Picture Overview

PixelBase uses a **dual-token strategy**:

| Token | Kind | Lifetime | Stored where |
|---|---|---|---|
| **Access token** | Signed JWT (HS256) | 30 minutes | Client memory / sessionStorage |
| **Refresh token** | Opaque random string | 30 days | DB (hashed) + client sessionStorage |

The access token proves identity on every API call.  
The refresh token is used **only** to mint a new access token when the old one expires.

### Why two tokens?

- Short-lived access tokens limit the damage window if one is stolen.
- The long-lived refresh token lives in the DB, so it **can be revoked** (logout, rotation).
- Access tokens are stateless JWTs — validated by signature, no DB hit needed for every request.  
  After logout, the access token's `jti` is written to a blocklist so it is also invalidated.

---

## 2. Database Layer — What Gets Stored

Three tables power the auth system.

### `users`

```python
# app/users/models.py
class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    email: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    username: Mapped[str] = mapped_column(String(30), unique=True, index=True)
    hashed_password: Mapped[str] = mapped_column(String(255))
    bio: Mapped[str | None] = mapped_column(String(150), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
```

Passwords are never stored in plain text — they go through `PasswordHash.recommended()` (argon2id by default via `pwdlib`).

---

### `refresh_tokens`

```python
class RefreshToken(Base):
    __tablename__ = "refresh_tokens"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
```

Key design choices:

- **`token_hash`** — only the SHA-256 hash of the token is stored; the raw token exists only on the client. Even if the DB is dumped, tokens cannot be replayed.
- **`revoked_at`** — `NULL` means active; a timestamp means it has been used or explicitly revoked.
- **`expires_at`** — hard expiry independent of revocation.
- `ondelete="CASCADE"` — deleting a user also deletes all their refresh tokens automatically.

---

### `revoked_access_tokens`

```python
class RevokedAccessToken(Base):
    __tablename__ = "revoked_access_tokens"

    id: Mapped[int] = mapped_column(primary_key=True)
    jti: Mapped[str] = mapped_column(String(36), unique=True, index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    revoked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
```

- **`jti`** (JWT ID) — a unique ID embedded in every access token at creation.
- When a user logs out, the access token's `jti` is blocklisted here.
- `expires_at` mirrors the token's own expiry — allows a background job to purge stale rows later.

---

## 3. Security Utilities

Everything lives in [`app/users/security.py`](file:///D:/Instagram/app/users/security.py).

### Password hashing

```python
password_hash = PasswordHash.recommended()  # argon2id

def hash_password(password: str) -> str:
    return password_hash.hash(password)

def verify_password(password: str, hashed_password: str) -> bool:
    return password_hash.verify(password, hashed_password)
```

### Access token creation

```python
def create_access_token(subject: str) -> tuple[str, str, datetime]:
    jti = str(secrets.token_urlsafe(24))          # unique token ID
    expires = datetime.now(UTC) + timedelta(minutes=settings.access_token_expire_minutes)
    token = jwt.encode(
        {"sub": subject, "jti": jti, "type": "access", "exp": expires},
        settings.jwt_secret,
        algorithm=settings.jwt_algorithm,
    )
    return token, jti, expires
```

The JWT payload carries:

| Claim | Purpose |
|---|---|
| `sub` | User ID (string) |
| `jti` | Unique token ID — used for blocklisting |
| `type` | `"access"` — prevents refresh tokens from being used as access tokens |
| `exp` | Expiry timestamp — verified automatically by `python-jose` |

### Refresh token creation

```python
def create_refresh_token() -> tuple[str, str, datetime]:
    token = secrets.token_urlsafe(48)           # 48-byte opaque random string
    expires = datetime.now(UTC) + timedelta(days=settings.refresh_token_expire_days)
    return token, hash_token(token), expires

def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()
```

The function returns `(raw_token, hash, expires)`:

- **Raw token** → sent to the client, never stored.
- **Hash** → stored in the DB.
- **Expires** → stored in the DB.

---

## 4. Token Issuance at Login / Register

```python
# app/users/router.py

def issue_tokens(user: User, db: Session) -> Token:
    access_token, _, _ = create_access_token(str(user.id))
    refresh_token, refresh_hash, refresh_expires = create_refresh_token()
    db.add(RefreshToken(user_id=user.id, token_hash=refresh_hash, expires_at=refresh_expires))
    db.commit()
    return Token(access_token=access_token, refresh_token=refresh_token)
```

Every successful login or sign-up calls `issue_tokens`, which:

1. Creates a **new access token** (JWT, 30 min).
2. Creates a **new refresh token** (opaque, 30 days).
3. Persists only the refresh token's **hash** + expiry to the DB.
4. Returns both raw tokens to the client.

The response shape (from `Token` schema):

```json
{
  "access_token": "<JWT>",
  "token_type": "bearer",
  "refresh_token": "<opaque-64-chars>"
}
```

---

## 5. Refresh-Token Rotation

```python
# app/users/router.py  — POST /api/v1/auth/refresh

@router.post("/refresh", response_model=Token)
def refresh(payload: RefreshRequest, db: Session = Depends(get_db)):
    # 1. Look up the record by hash
    token_record = db.scalar(
        select(RefreshToken).where(RefreshToken.token_hash == hash_token(payload.refresh_token))
    )
    now = datetime.now(UTC)
    # Normalise timezone (SQLite may drop tzinfo)
    expires_at = token_record.expires_at.replace(tzinfo=UTC) if token_record and token_record.expires_at.tzinfo is None \
                 else (token_record.expires_at if token_record else None)

    # 2. Validate — must exist, not revoked, not expired
    if not token_record or token_record.revoked_at or expires_at <= now:
        raise HTTPException(status_code=401, detail="Invalid or expired refresh token")

    # 3. Look up the owner
    user = db.get(User, token_record.user_id)
    if not user:
        raise HTTPException(status_code=401, detail="Invalid refresh token")

    # 4. ROTATE — revoke the old token, issue brand-new pair
    token_record.revoked_at = now    # old refresh token is dead
    result = issue_tokens(user, db)  # new access + refresh tokens issued
    return result
```

### What "rotation" means

Every time you call `/refresh`, the **old refresh token is immediately revoked** and a **brand-new pair** (access + refresh) is returned.

```
Client sends old_refresh_token
    → Server finds record
    → Server marks old record revoked_at = now
    → Server creates new refresh token in DB
    → Server returns new_access_token + new_refresh_token
Client stores new pair, discards old
```

This means:

- A stolen refresh token can only be used **once** — the legitimate client's next refresh will detect the token is already revoked.
- Every rotation extends the session for another 30 days automatically.

> [!IMPORTANT]
> If the same refresh token is used twice (replay attack), the second call will get a 401 because `revoked_at` is already set. In a stricter implementation you'd also revoke all tokens for that user ("family invalidation"), but the current setup stops replays at minimum.

---

## 6. Logout — Revoking Both Tokens

```python
# app/users/router.py  — POST /api/v1/auth/logout

@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
def logout(
    payload: RefreshRequest,               # body: { "refresh_token": "..." }
    token: str = Depends(oauth2_scheme),   # Authorization: Bearer <access_token>
    db: Session = Depends(get_db),
):
    now = datetime.now(UTC)

    # ── Step 1: Revoke the refresh token ──────────────────────────────
    refresh_record = db.scalar(
        select(RefreshToken).where(RefreshToken.token_hash == hash_token(payload.refresh_token))
    )
    if refresh_record and not refresh_record.revoked_at:
        refresh_record.revoked_at = now

    # ── Step 2: Blocklist the access token ────────────────────────────
    try:
        access_payload = jwt.decode(token, settings.jwt_secret, algorithms=[settings.jwt_algorithm])
        jti = access_payload.get("jti")
        expires = access_payload.get("exp")
        if jti and expires:
            already_revoked = db.scalar(
                select(RevokedAccessToken).where(RevokedAccessToken.jti == jti)
            )
            if not already_revoked:
                db.add(RevokedAccessToken(jti=jti, expires_at=datetime.fromtimestamp(expires, UTC)))
    except (JWTError, TypeError, ValueError):
        pass   # malformed / expired token — still complete the logout cleanly

    db.commit()
```

### Two-phase logout

| Phase | What happens | Why |
|---|---|---|
| **1 — Refresh revocation** | `revoked_at` is set on the refresh token row | Prevents silent re-auth with the old refresh token |
| **2 — Access blocklist** | `jti` is inserted into `revoked_access_tokens` | Invalidates the JWT immediately, even though it hasn't expired yet |

The `try/except` around the access token decode is intentional: if the access token is already expired or malformed (e.g., the user clears storage midway), logout still succeeds and the refresh token is still revoked.

---

## 7. Protected-Route Guard (`get_current_user`)

```python
# app/users/router.py

def get_current_user(token: str = Depends(oauth2_scheme), db: Session = Depends(get_db)) -> User:
    credentials_error = HTTPException(status_code=401, detail="Could not validate credentials")

    # ── Step 1: Decode & validate the JWT ────────────────────────────
    try:
        payload = jwt.decode(token, settings.jwt_secret, algorithms=[settings.jwt_algorithm])
        user_id = payload.get("sub")
        jti = payload.get("jti")
        if not user_id or payload.get("type") != "access" or not jti:
            raise credentials_error
    except JWTError as exc:
        raise credentials_error from exc

    # ── Step 2: Check the revocation blocklist ────────────────────────
    if db.scalar(select(RevokedAccessToken).where(RevokedAccessToken.jti == jti)):
        raise credentials_error

    # ── Step 3: Load the user ─────────────────────────────────────────
    try:
        user = db.get(User, int(user_id))
    except (TypeError, ValueError):
        raise credentials_error
    if not user:
        raise credentials_error

    return user
```

This dependency is injected into any protected endpoint:

```python
@router.get("/me", response_model=UserRead)
def read_current_user(current_user: User = Depends(get_current_user)):
    return current_user
```

### The three-check gauntlet

```
Request with Authorization: Bearer <jwt>
   │
   ▼
1. Signature valid? Claims present (sub, jti, type="access")? exp not past?
   ├── NO  → 401
   ▼
2. jti in revoked_access_tokens table?
   ├── YES → 401 (logged-out token)
   ▼
3. User with id=sub exists in users table?
   ├── NO  → 401
   ▼
   ✓ Return User object to route handler
```

---

## 8. Frontend Session Handling

All session logic lives in [`frontend/src/App.jsx`](file:///D:/Instagram/frontend/src/App.jsx).

### Storage

```js
const TOKEN_KEY = 'pixelbase.auth';

const readAuth  = () => { try { return JSON.parse(sessionStorage.getItem(TOKEN_KEY)) || null; } catch { return null; } };
const saveAuth  = (auth) => sessionStorage.setItem(TOKEN_KEY, JSON.stringify(auth));
const clearAuth = () => sessionStorage.removeItem(TOKEN_KEY);
```

`sessionStorage` is used deliberately:
- Tokens are scoped to the **browser tab** — closing the tab clears them.
- Tokens are **not** in `localStorage` (which persists across sessions and is accessible to any script in the same origin for longer).
- Tokens are **not** in cookies (which would require CSRF protection).

### Refresh on page reload

```js
useEffect(() => {
  const saved = readAuth();
  if (!saved) return;              // no session → show login

  refreshAccessToken(saved.refresh_token)
    .then((next) => { saveAuth(next); setAuth(next); })   // new pair stored
    .catch(() => { clearAuth(); setAuth(null); })          // session expired → logout
    .finally(() => setIsLoading(false));
}, []);   // empty deps → runs exactly once on mount
```

When the app loads:

1. It reads whatever is in `sessionStorage`.
2. If a refresh token exists, it immediately calls `/api/v1/auth/refresh`.
3. On success, the **new** access + refresh pair replaces the old one.
4. On failure (expired / revoked), the session is cleared and the login form shown.

This means **the access token in storage is always fresh** — you never use a 30-minute-old access token from storage; you always get a new one on mount.

### Login / sign-in callback

```js
const signedIn = (next) => { saveAuth(next); setAuth(next); window.location.hash = ''; };
```

After a successful login API call, `signedIn` is called with the token pair. It saves to `sessionStorage` and updates React state.

### Logout

```js
async function logout() {
  const saved = readAuth();
  if (saved) {
    await fetch('/api/v1/auth/logout', {
      method: 'POST',
      headers: {
        Authorization: `Bearer ${saved.access_token}`,
        'Content-Type': 'application/json',
      },
      body: JSON.stringify({ refresh_token: saved.refresh_token }),
    }).catch(() => {});   // fire-and-forget; clear locally regardless
  }
  clearAuth();    // remove from sessionStorage
  setAuth(null);  // re-render to login
}
```

- Sends **both** tokens to `/logout` so the server can blocklist them.
- Clears the local session unconditionally — even if the network call fails the user is logged out of the UI.

### Temporary home page ("Hello")

```jsx
function HomePage({ auth, onLogout }) {
  return (
    <main className="home-shell">
      <div className="home-card">
        <a className="brand" href="#">
          <img src="/PixelBase-logo-icon.svg" alt="" />
          <span>PixelBase</span>
        </a>
        <p className="eyebrow">Home</p>
        <h1>Hello, <em>{auth.username || 'there'}.</em></h1>
        <p className="subcopy">Your PixelBase space is ready.</p>
        <button type="button" onClick={onLogout}>Log out</button>
      </div>
    </main>
  );
}
```

`auth.username` comes from the token pair stored in `sessionStorage`. The `/me` endpoint is called to populate user details; `auth` is whatever the login / refresh responses returned.

> [!NOTE]
> The current `Token` schema doesn't include `username` in the response — `auth.username` will be `undefined` in the current backend. A next step would be adding user info (id, username) to the token response or making a `/me` call after login.

---

## 9. End-to-End Flow Diagrams

### Login flow

```mermaid
sequenceDiagram
    participant C as Client (Browser)
    participant A as FastAPI
    participant D as Database

    C->>A: POST /api/v1/auth/login<br/>(email, password)
    A->>D: SELECT user WHERE email=...
    D-->>A: User row
    A->>A: verify_password(plain, hashed)
    A->>A: create_access_token(user.id)
    A->>A: create_refresh_token()
    A->>D: INSERT INTO refresh_tokens<br/>(user_id, token_hash, expires_at)
    A-->>C: { access_token, refresh_token }
    C->>C: sessionStorage.setItem(tokens)
```

---

### Refresh rotation flow

```mermaid
sequenceDiagram
    participant C as Client
    participant A as FastAPI
    participant D as Database

    C->>A: POST /api/v1/auth/refresh<br/>{ refresh_token: old_token }
    A->>A: hash_token(old_token)
    A->>D: SELECT refresh_tokens WHERE token_hash=hash
    D-->>A: RefreshToken row
    A->>A: check: not revoked, not expired
    A->>D: UPDATE refresh_tokens SET revoked_at=now
    A->>A: create_access_token(user.id)
    A->>A: create_refresh_token()
    A->>D: INSERT INTO refresh_tokens (new row)
    A-->>C: { new_access_token, new_refresh_token }
    C->>C: sessionStorage.setItem(new tokens)
```

---

### Logout flow

```mermaid
sequenceDiagram
    participant C as Client
    participant A as FastAPI
    participant D as Database

    C->>A: POST /api/v1/auth/logout<br/>Authorization: Bearer <access_token><br/>{ refresh_token }
    A->>D: UPDATE refresh_tokens SET revoked_at=now
    A->>A: jwt.decode(access_token) → extract jti
    A->>D: INSERT INTO revoked_access_tokens (jti, expires_at)
    A-->>C: 204 No Content
    C->>C: clearAuth() — sessionStorage removed
    C->>C: setAuth(null) — login page shown
```

---

### Protected route check

```mermaid
sequenceDiagram
    participant C as Client
    participant A as FastAPI
    participant D as Database

    C->>A: GET /api/v1/auth/me<br/>Authorization: Bearer <jwt>
    A->>A: jwt.decode → extract sub, jti, type
    A->>D: SELECT revoked_access_tokens WHERE jti=...
    D-->>A: (none found)
    A->>D: SELECT users WHERE id=sub
    D-->>A: User row
    A-->>C: 200 { id, email, username, ... }
```

---

### Page reload / session restore

```mermaid
sequenceDiagram
    participant C as Client (React)
    participant A as FastAPI
    participant D as Database

    Note over C: App mounts
    C->>C: readAuth() from sessionStorage
    C->>A: POST /api/v1/auth/refresh<br/>{ refresh_token: stored_token }
    A->>D: Validate + rotate
    D-->>A: OK
    A-->>C: { new_access_token, new_refresh_token }
    C->>C: saveAuth(new tokens)
    C->>C: setIsLoading(false) — render HomePage
```

---

## 10. Why Each Design Decision Was Made

| Decision | Reason |
|---|---|
| Opaque refresh tokens (not JWT) | Can be revoked server-side; no information leakage in the token itself |
| SHA-256 hash stored in DB | Raw token never touches the DB — a DB breach doesn't expose live tokens |
| JWT for access tokens | Stateless validation for most requests; only blocklisted tokens need a DB hit |
| `jti` in access token | Enables selective revocation on logout without revoking all user sessions |
| `type: "access"` claim | Prevents a refresh token from being misused as an access token |
| `sessionStorage` not `localStorage` | Tab-scoped; automatically cleared when the tab closes; not persisted cross-session |
| Refresh on every page mount | Access tokens from storage can be up to 30 min old; rotating ensures freshness |
| `try/except` in logout access-token decode | Graceful degradation — logout works even with a malformed/expired access token |
| `ondelete="CASCADE"` on `refresh_tokens` | Deleting a user automatically cleans up all their tokens |

---

## 11. Config Reference

```python
# app/core/config.py

class Settings(BaseSettings):
    database_url: str = "sqlite:///./pixelbase.db"
    jwt_secret: str = "change-this-in-development"   # ← MUST be overridden in prod
    jwt_algorithm: str = "HS256"
    access_token_expire_minutes: int = 30             # 30 min access token lifetime
    refresh_token_expire_days: int = 30               # 30 day refresh token lifetime
```

Override via `.env` file or environment variables:

```env
JWT_SECRET=your-256-bit-random-secret
DATABASE_URL=postgresql+psycopg2://user:pass@host/db
ACCESS_TOKEN_EXPIRE_MINUTES=15
REFRESH_TOKEN_EXPIRE_DAYS=7
```

> [!CAUTION]
> Never use the default `jwt_secret` in production. Generate one with:
> ```bash
> python -c "import secrets; print(secrets.token_hex(32))"
> ```

---

*Last updated: 2026-09-22 | PixelBase Auth — Phase 0*
