"""
Application settings, loaded from environment variables or the `.env` file.
(Carried over from ConnectHub; settings for later phases arrive with them.)

Android analogy: BuildConfig / local.properties. Values that change per
environment (dev, test, production) live here, never hard-coded in the code.
"""

from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

# app/core/config.py -> go up 3 levels to reach the project root.
PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent


class Settings(BaseSettings):
    """Each attribute is read from the env variable with the same (upper-case) name."""

    app_name: str = "DevJourney API"
    app_version: str = "0.8.0"  # the phase: shown in /docs and on every trace

    # Log every SQL statement. Turn on while learning to SEE what the ORM sends.
    sql_echo: bool = False

    # Required (no default): the app refuses to start without it.
    # postgresql+asyncpg://... = PostgreSQL through the ASYNC driver.
    database_url: str

    # Only needed by the test suite.
    test_database_url: str | None = None

    # Connection pool: in an async app, THE limit on concurrent database work
    # (see app/core/database.py).
    db_pool_size: int = 10
    db_max_overflow: int = 10
    # How long a request may WAIT for a free connection before giving up (503).
    db_pool_timeout_seconds: float = 10

    # All business endpoints live under this prefix, e.g. /api/v1/roadmaps.
    api_v1_prefix: str = "/api/v1"

    # --- Authentication (as in every earlier project) ---------------------
    # Signs the access tokens. Required, at least 32 characters.
    jwt_secret_key: str = Field(min_length=32)
    jwt_algorithm: str = "HS256"
    access_token_expire_minutes: int = 60
    refresh_token_expire_days: int = 30

    # How many Argon2 hashes may run at the same time (Evently Phase 2's
    # measurement: about CPU cores / 4).
    password_hash_concurrency: int = Field(default=2, ge=1)

    # Used by scripts/seed_demo_data.py: every seeded account logs in with it.
    demo_user_password: str | None = None

    # --- Rate limits, requests per minute (Evently Phase 7) -----------------
    rate_limit_enabled: bool = True
    login_limit_per_ip_per_minute: int = Field(default=20, ge=1)
    login_limit_per_email_per_minute: int = Field(default=5, ge=1)
    register_limit_per_ip_per_minute: int = Field(default=10, ge=1)
    # Phase 6: the apps search on every pause in typing (250-300 ms debounce),
    # so a fast typist sends ~3 a second for a moment. 120 a minute is plenty
    # for a person and still stops a script from hammering the index.
    search_limit_per_user_per_minute: int = Field(default=120, ge=1)

    # --- The catalog (NEW in DevJourney) -------------------------------------
    # How long a phone or a CDN may reuse a catalog answer WITHOUT asking
    # again (Cache-Control: max-age). After that it asks with If-None-Match
    # and usually gets a tiny 304. See app/core/http_cache.py.
    catalog_max_age_seconds: int = Field(default=300, ge=0)

    # --- Phase 7: the worker, reminders, push, exports ------------------------
    # Redis: arq's job queue lives here (nothing else yet). Database 4 is
    # DevJourney's (Momentum uses 0/14/15, ConnectHub 2/12); the tests use 13.
    redis_url: str = "redis://localhost:6379/4"
    worker_max_jobs: int = Field(default=10, ge=1)  # jobs ONE worker process runs at the same time
    worker_shutdown_wait_seconds: int = Field(default=20, ge=1)

    # "log": every push goes to the server log (development, no Firebase project).
    # "fcm": Firebase Cloud Messaging with the service-account key below.
    push_provider: str = Field(default="log", pattern="^(log|fcm)$")
    # The Firebase service-account JSON (a SECRET: keep it outside git, e.g. secrets/).
    firebase_credentials_file: str | None = None

    # A reminder that couldn't go out on time (worker down, Redis down) is
    # DROPPED after this long: "Time to learn!" at 15:00 for a 09:00 reminder
    # is noise, not help.
    reminder_max_lateness_minutes: int = Field(default=30, ge=1)
    # The least time between two NUDGES (daily reminder, streak alert) to one person.
    reminder_quiet_gap_minutes: int = Field(default=120, ge=0)
    # Devices not seen for this long are forgotten (their tokens are almost certainly dead).
    device_stale_days: int = Field(default=60, ge=1)
    # POST /me/reminders/test: a "send me a test notification" button. Per user.
    test_push_limit_per_user_per_minute: int = Field(default=3, ge=1)

    # Data exports ("download my data"): ZIP files written here (git-ignored).
    export_dir: Path = PROJECT_ROOT / "var" / "exports"
    export_link_minutes: int = Field(default=15, ge=1)  # a download link works this long
    export_keep_hours: int = Field(default=24, ge=1)  # then the file is deleted
    exports_per_day: int = Field(default=3, ge=1)  # per user, rolling 24 hours

    # Logging: LOG_JSON=true for servers (one JSON object per line).
    log_level: str = "INFO"
    log_json: bool = False

    # Phase 8: OpenTelemetry tracing (app/core/tracing.py). Off by default;
    # Docker Compose turns it on and runs Jaeger (OTLP over HTTP on 4318).
    otel_enabled: bool = False
    otel_exporter_endpoint: str = "http://localhost:4318"
    otel_sample_ratio: float = Field(default=1.0, ge=0, le=1)

    # Phase 8: read by docker-compose.yml (the Compose database's password),
    # never by the app. Declared so the settings accept it in .env.
    postgres_password: str | None = None

    model_config = SettingsConfigDict(
        env_file=PROJECT_ROOT / ".env",
        env_file_encoding="utf-8",
    )


# One shared instance: `from app.core.config import settings`
settings = Settings()
