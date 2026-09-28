# PixelBase Phase 0 Checklist

Phase 0 is the foundation milestone from the [product requirements](prd.md). This document records what is complete, what is partially complete, and what remains before Phase 0 can be considered finished.

## Status summary

**Overall status: In progress**

The project has a working backend foundation, PostgreSQL database, user registration/login API, refresh-token rotation and revocation, and a React authentication flow with a temporary signed-in home page. Profile functionality, automated tests, and production deployment work are still pending. Password reset and email verification are intentionally deferred until email delivery infrastructure is selected and configured.

## Completed

### Project and infrastructure

- [x] Project renamed to **PixelBase**.
- [x] FastAPI backend structure created under `app/`.
- [x] Shared configuration and database modules created.
- [x] Docker Compose PostgreSQL service renamed to `pixelbase-postgres`.
- [x] `pixelbase` PostgreSQL database and user created.
- [x] Alembic migration system configured.
- [x] Initial users-table migration applied successfully.
- [x] API health endpoint available at `GET /health`.

### Authentication backend

- [x] User model created with email, username, password hash, bio, and timestamps.
- [x] Email/password registration endpoint created:
  `POST /api/v1/auth/register`
- [x] Password hashing implemented with Argon2 through `pwdlib`.
- [x] Duplicate email and username protection implemented.
- [x] Username format and length validation implemented.
- [x] Login endpoint created:
  `POST /api/v1/auth/login`
- [x] JWT access-token generation implemented.
- [x] Refresh tokens persisted, rotated, expired, and revoked on use.
- [x] Logout revokes the refresh token and current access-token JTI.
- [x] Protected current-user dependency and endpoint created:
  `GET /api/v1/auth/me`
- [x] Registration and login manually verified against PostgreSQL.

### Frontend foundation

- [x] React + Vite frontend created under `frontend/`.
- [x] PixelBase SVG logo added to the brand assets and frontend public assets.
- [x] Responsive, single-screen login page created.
- [x] Login page no longer includes the right-side promotional panel.
- [x] Login form connected to the backend through the Vite development proxy.
- [x] Signup page created at `/#signup`.
- [x] Signup form connected to the registration API.
- [x] Frontend production build passes successfully.
- [x] Frontend smoke-tested successfully on port `5173`.

## Partially complete

### Authentication

- [x] Frontend stores the current session in `sessionStorage` and refreshes it on reload.
- [x] Frontend redirects authenticated users to a temporary hello home page.
- [x] Refresh-token flow and rotation are implemented.
- [x] Logout and token revocation are implemented.
- [ ] **Deferred:** Password reset and email verification are not implemented yet.
  - **Reason:** These flows require an email delivery provider or SMTP setup, verified sender/domain configuration, email templates, and local development email testing. They are postponed until that infrastructure is ready.

### Quality and operations

- [ ] Automated backend tests are not yet established.
- [ ] Frontend component and interaction tests are not yet established.
- [ ] API error/loading states need a final UX pass.
- [ ] Production frontend serving and deployment configuration are pending.
- [ ] CORS and production environment settings need to be configured before separate frontend/backend deployment.

## Pending Phase 0 work

### Profile

- [ ] Add profile read endpoint.
- [ ] Add profile update endpoint for bio and username.
- [ ] Enforce username uniqueness at both validation and database levels.
- [ ] Add avatar upload/storage implementation.
  - **Decision:** Use MinIO as the local Docker-based S3-compatible object store; store avatar object keys/media references in PostgreSQL, not image blobs.
- [ ] Add avatar URL or media reference to the API response.
- [ ] Add profile page in React.
- [ ] Add profile editing UI.

### Authentication completion

- [x] Implement access-token storage and authenticated frontend state.
- [x] Implement refresh tokens and token rotation/expiry handling.
- [x] Add logout flow.
- [x] Add protected-route behavior.
- [ ] Add automated tests for registration, login, duplicate accounts, invalid credentials, and protected endpoints.
- [ ] **Deferred:** Add password reset and email verification after email delivery infrastructure is selected and configured.

## Recommended next order

1. Add backend tests for the authentication behavior that already exists.
2. Complete access-token handling in the React app and add a signed-in landing page.
3. Implement profile read/update endpoints.
4. Add avatar upload handling using the selected MinIO/S3-compatible storage strategy.
5. Build the profile screen and profile editing UI.
6. Re-run the full Phase 0 checklist before starting Phase 1 content features.

## Verification commands

From the project root:

```powershell
docker compose up -d db
.\.venv\Scripts\python.exe -m alembic upgrade head
```

For the frontend:

```powershell
cd frontend
npm install
npm run dev
```

Frontend: `http://localhost:5173`  
Backend API docs: `http://127.0.0.1:8000/docs`
