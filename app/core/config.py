from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    database_url: str = "sqlite:///./pixelbase.db"
    jwt_secret: str = "change-this-in-development"
    jwt_algorithm: str = "HS256"
    access_token_expire_minutes: int = 30
    refresh_token_expire_days: int = 30
    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173"
    admin_user_id: int | None = None
    admin_username: str = "admin"
    admin_email: str = "admin@pixelbase.local"
    admin_password: str = ""
    minio_endpoint: str = "http://127.0.0.1:9000"
    minio_access_key: str = "minioadmin"
    minio_secret_key: str = "minioadmin"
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

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")


settings = Settings()
