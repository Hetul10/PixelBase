from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    database_url: str = "sqlite:///./pixelbase.db"
    jwt_secret: str
    jwt_algorithm: str = "HS256"
    access_token_expire_minutes: int = 30
    refresh_token_expire_days: int = 30
    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173"
    admin_user_id: int | None = None
    admin_username: str = "admin"
    admin_email: str = "admin@pixelbase.local"
    admin_password: str = ""
    minio_endpoint: str = "http://127.0.0.1:9000"
    minio_access_key: str
    minio_secret_key: str
    minio_bucket: str = "pixelbase"

    # --- Database connection pool (PostgreSQL only; SQLite ignores these) ---
    database_pool_size: int = 5
    database_max_overflow: int = 5
    database_pool_timeout_seconds: int = 30
    database_pool_recycle_seconds: int = 1800
    database_pool_pre_ping: bool = True

    # Set to False only inside the test fixture so TestClient startup never
    # probes the developer/production database.  Production and normal local
    # runs keep this True so a misconfigured URL is detected at boot time.
    database_startup_check: bool = True

    # --- Post media upload limits ---
    # Maximum raw upload size accepted before any decoding begins.
    post_max_upload_bytes: int = 10 * 1024 * 1024  # 10 MB

    # Maximum image dimensions after Pillow opens the image.
    post_max_width: int = 10_000
    post_max_height: int = 10_000

    # Maximum total pixel count (width × height) — decompression-bomb guard.
    post_max_pixels: int = 50_000_000  # 50 megapixels

    # Output variant dimensions.
    post_display_max_side: int = 1080  # longest side of display WebP
    post_thumbnail_max_side: int = 320  # longest side of thumbnail WebP

    # Worker/processing timeouts and retry limits.
    post_worker_max_attempts: int = 5          # terminal failure after this many tries
    post_worker_lease_seconds: int = 300        # worker holds a lease for 5 min
    post_worker_backoff_initial_seconds: int = 5
    post_worker_backoff_cap_seconds: int = 300  # 5-minute backoff ceiling

    # How long completed idempotency records are kept before cleanup removes them.
    post_idempotency_ttl_hours: int = 24

    # --- In-process rate limiting (per-process only; use shared storage before multi-process) ---
    rate_limit_enabled: bool = True
    rate_limit_window_seconds: int = 60
    rate_limit_post_create_max: int = 30
    rate_limit_follow_max: int = 60
    rate_limit_like_max: int = 120
    rate_limit_comment_max: int = 60
    rate_limit_save_max: int = 120
    rate_limit_login_ip_max: int = 100
    rate_limit_login_identifier_max: int = 10

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    @field_validator("jwt_secret")
    @classmethod
    def validate_jwt_secret(cls, value: str) -> str:
        normalized = value.strip().casefold()
        forbidden = {
            "change-this-in-development",
            "change-me",
            "your-secret-key",
            "your-jwt-secret",
            "placeholder",
            "secret",
        }
        if (
            len(value) < 32
            or normalized in forbidden
            or "replace-me" in normalized
            or "replace-with" in normalized
        ):
            raise ValueError("JWT_SECRET must be a unique secret of at least 32 characters")
        return value


settings = Settings()
