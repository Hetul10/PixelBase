# PixelBase — Engineering Best Practices

Practices that matter more than any single feature — they're what separates a tutorial project from something you can keep extending for months without it turning into a mess.

---

## 1. Project structure
- Organize by **domain/feature**, not by technical layer — `app/posts/`, `app/users/`, `app/notifications/` each with their own `router.py`, `models.py`, `schemas.py`, `service.py`. Avoid one giant `models.py` for the whole app.
- Keep a `core/` module for cross-cutting stuff: config, DB session, auth dependencies, exception handlers.
- One `schemas.py` (Pydantic) per domain, kept separate from `models.py` (SQLAlchemy) — never expose ORM models directly in API responses.

## 2. API design
- Version your API from day one: `/api/v1/...`. You *will* make breaking changes later.
- Use consistent response shapes (e.g., always `{data, error, meta}` or pick FastAPI's default and stick to it) — inconsistency across endpoints is the #1 thing that makes an API annoying to consume later.
- Write the OpenAPI/Swagger description for every endpoint as you build it (FastAPI gives you this for free — use it, don't leave it blank).

## 3. Database
- Use **Alembic migrations for every schema change**, no exceptions, even in solo projects — future-you will thank present-you when you need to reset a dev DB or deploy.
- Index every foreign key and every column you filter/sort on (`user_id`, `created_at`, `post_id`). Missing indexes are the most common cause of "why is this suddenly slow at 10k rows."
- Never store denormalized counts (like counts, follower counts) as the *only* source of truth — keep a way to recompute them from raw data if they drift.

## 4. Async & background jobs
- Anything that isn't needed for the immediate HTTP response (thumbnail generation, notification fan-out, video transcode) goes through **Celery**, not inline in the request handler.
- Make background tasks **idempotent** — a retried Celery task (which *will* happen) shouldn't double-send a notification or double-process a video.
- Always set task timeouts and retry limits; an unbounded retry loop on a bad task is a classic way to quietly burn resources for days.

## 5. Testing
- Unit test the **service layer** (business logic), not just the API endpoints — this lets you refactor routing without rewriting all your tests.
- At minimum, test: auth edge cases, duplicate-like prevention, and the fan-out feed logic — these are the places bugs hide.
- Use a separate test database, never your dev database, and reset it between test runs.

## 6. Error handling & logging
- Centralize exception handling (FastAPI global exception handlers) — don't scatter `try/except` with inconsistent error shapes across every route.
- Log with **structured logging** (JSON logs with `request_id`, `user_id`, `endpoint`) from the start — grepping plain-text logs across async services is painful in hindsight.
- Never log secrets, passwords, or tokens — set this rule before you accidentally do it once.

## 7. Security basics (don't skip even in a learning project)
- Hash passwords with bcrypt/argon2, never store plaintext or reversible-encrypted passwords.
- Validate and sanitize all user input (Pydantic handles most of this, but double-check file uploads especially — check file type/size server-side, not just client-side).
- Rate-limit auth endpoints specifically (login, signup) to prevent brute force, separate from general API rate limiting.

## 8. Git & workflow
- Commit in small, logical units with meaningful messages — "add like idempotency check" not "fixes."
- Use feature branches even solo — it keeps `main` always in a working state, which matters once you're deploying/demoing.
- Write a `README.md` per major feature/module explaining *why* it's designed the way it is, not just what it does — this is what actually helps you (or an interviewer reading your repo) six months later.

## 9. Documentation habit that compounds
- For every non-trivial design decision (fan-out strategy, caching approach, why Celery over inline processing), write **one paragraph** explaining the tradeoff you considered and why you chose what you chose. This is genuinely the highest-leverage habit for long-term maintainability — and it doubles as interview prep, since "walk me through a design decision" is exactly what gets asked.
