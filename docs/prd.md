# PixelBase — Product Requirements Document (PRD)

A working spec for a self-teaching project. Treat this like a real PRD you'd write at work — it forces you to think before you code, which is half the actual skill you're building.

---

## 1. Overview
**Product:** A media-sharing social app (photos, videos, follows, likes, comments, notifications) built to learn backend system design end-to-end.
**Goal:** Not "clone Instagram pixel-for-pixel" — the goal is to hit the *same engineering problems* Instagram hits (write-heavy social graphs, media delivery at scale, async notifications) at a scale small enough to build solo, then reason about how it'd scale further.

## 2. Success criteria for this project
- Every feature below is implemented with a clear data model and API contract.
- You can explain, for each feature, *why* it's designed the way it is — not just that it works.
- The system survives a basic load test (e.g., simulate 1000 concurrent likes on one post) without falling over, or you understand exactly *why* it fell over and how you'd fix it.

## 3. Scope — phased, so each phase sets up the next

### Phase 0 — Foundation
| Feature | Requirement |
|---|---|
| Auth | Email/password signup+login, JWT access + refresh tokens, password hashing (bcrypt/argon2) |
| Profile | Create/edit bio, avatar upload, username uniqueness |

### Phase 1 — Core content loop
| Feature | Requirement |
|---|---|
| Photo post | Upload → resize → store (S3-style) → thumbnail generated async |
| Follow/unfollow | Directed graph, follower/following counts denormalized |
| Like | Idempotent (one like per user per post), fast read of count |
| Comment | Threaded or flat (decide explicitly), paginated |

### Phase 2 — Feed & discovery
| Feature | Requirement |
|---|---|
| Home feed | Chronological first, then add ranking; must handle a "celebrity" account with 10k+ followers without falling over |
| Explore page | Trending posts by engagement velocity, not just total likes |
| Search | Username + hashtag search with prefix/fuzzy match |

### Phase 3 — Real-time & async
| Feature | Requirement |
|---|---|
| Notifications | Like/comment/follow events → queued → batched → delivered (in-app minimum, push optional) |
| Live counters | Like count updates without a page refresh (WebSocket or polling) |
| Stories | 24h TTL content, auto-expiry job |

### Phase 4 — Video
| Feature | Requirement |
|---|---|
| Video upload | Chunked upload, background transcode (FFmpeg) into 2–3 resolutions |
| Adaptive playback | HLS manifest, client picks quality based on bandwidth |

### Phase 5 — Hardening (this is the part most tutorials skip, and it's the most valuable)
| Feature | Requirement |
|---|---|
| Rate limiting | Cap likes/comments/posts per user per minute |
| Load test | Identify and fix at least one real bottleneck under simulated load |
| Observability | Structured logs + basic metrics (request latency, error rate) across services |

## 4. Non-functional requirements
- **Consistency:** like/follower counts may be eventually consistent (a few seconds' lag is fine); auth and post ownership must be strongly consistent.
- **Availability:** a single service (e.g., notifications) failing should not take down posting or viewing.
- **Latency target (self-imposed, for learning):** feed load under 300ms locally with cache; without cache, measure and compare.

## 5. Explicit non-goals
- Building your own CDN, ML recommendation model, or payment system — reference how they work, don't rebuild them from scratch.
- Perfect UI — this project is backend/systems-focused.

## 6. Suggested next step
Pick Phase 0 + Phase 1, and before writing any code, draft the data models (tables + relationships) for auth, posts, follows, and likes. That data model is the foundation everything else builds on — getting it right early saves the most future pain.
