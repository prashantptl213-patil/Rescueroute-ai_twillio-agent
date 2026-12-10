"""Centralized, validated application configuration.

All settings come from environment variables (or a ``.env`` file). Nothing in
this module may be sent to the frontend or to the language model: secrets are
wrapped in :class:`pydantic.SecretStr` so they never appear in ``repr`` output
or logs by accident.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import (
    AnyHttpUrl,
    Field,
    SecretStr,
    field_validator,
    model_validator,
)
from pydantic_settings import BaseSettings, SettingsConfigDict

# The repository root ``.env`` is shared by Docker Compose and local runs.
_BACKEND_DIR = Path(__file__).resolve().parent.parent
_ENV_FILES = (_BACKEND_DIR.parent / ".env", _BACKEND_DIR / ".env")

MIN_DASHBOARD_TOKEN_LENGTH = 32

Environment = Literal["development", "test", "staging", "production"]
LogLevel = Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]


def is_e164(value: str) -> bool:
    digits = value[1:]
    return value.startswith("+") and digits.isdigit() and 8 <= len(digits) <= 15


class Settings(BaseSettings):
    """Typed view of the process environment."""

    model_config = SettingsConfigDict(
        env_file=_ENV_FILES,
        env_file_encoding="utf-8",
        extra="ignore",
        str_strip_whitespace=True,
        case_sensitive=False,
    )

    # --- Application -------------------------------------------------------
    app_env: Environment = "development"
    app_host: str = "0.0.0.0"
    app_port: int = Field(default=8000, ge=1, le=65535)
    app_version: str = "0.1.0"
    log_level: LogLevel = "INFO"

    # --- Gemini Live -------------------------------------------------------
    google_api_key: SecretStr | None = None
    gemini_live_model: str = "gemini-4-live"
    gemini_voice: str = "Kore"
    # Voice activity detection tuning (unset = Gemini defaults; see gemini_live.py).
    gemini_vad_silence_ms: int | None = Field(default=None, ge=100, le=3000)
    gemini_vad_end_sensitivity: Literal["high", "low"] | None = None

    # --- AI features (operator copilot and call reviews) ------------------------
    # Which model provider powers the text AI features. "auto" picks Claude when ANTHROPIC_API_KEY is set,
    # otherwise Gemini when GOOGLE_API_KEY is set. The live voice agent always uses Gemini Live.
    ai_provider: Literal["auto", "claude", "gemini", "off"] = "auto"
    anthropic_api_key: SecretStr | None = None
    claude_model: str = "claude-opus-5-5"
    gemini_text_model: str = "gemini-3.8-flash"
    # After each call, an LLM writes a summary and scores sentiment and agent quality.
    enable_call_review: bool = True
    # A chat assistant in the dashboard that reads operations data and proposes changes for approval.
    enable_copilot: bool = True
    copilot_max_steps: int = Field(default=8, ge=1, le=20)

    # --- Twilio ------------------------------------------------------------
    twilio_account_sid: str | None = None
    twilio_auth_token: SecretStr | None = None
    twilio_phone_number: str | None = None
    # Only needed if the account signs webhooks with HMAC-SHA256 ("Webhook
    # Signature Settings"); otherwise Twilio signs with the Auth Token.
    twilio_webhook_shared_key: SecretStr | None = None
    # Secret for keyed hashes of caller numbers (rate limits, returning callers). Defaults to TWILIO_AUTH_TOKEN.
    caller_key_secret: SecretStr | None = None
    # What an answered call does: "media_stream" bridges the call audio to
    # Gemini Live (Phase 3+); "greeting" only speaks a connectivity test
    # message and hangs up (Phase 1, useful for debugging telephony alone).
    voice_pipeline: Literal["greeting", "media_stream"] = "media_stream"

    # --- Public endpoints and dashboard -------------------------------------
    public_base_url: AnyHttpUrl | None = None
    dashboard_token: SecretStr | None = None
    frontend_origin: str = "http://localhost:3000"

    # --- Storage -------------------------------------------------------------
    database_url: SecretStr = SecretStr("postgresql+asyncpg://rescue:rescue_dev_password@127.0.0.1:55432/rescue")
    redis_url: SecretStr = SecretStr("redis://127.0.0.1:56379/0")

    # --- Geographic services ---------------------------------------------------
    geocoding_base_url: AnyHttpUrl = AnyHttpUrl("https://nominatim.openstreetmap.org")
    routing_base_url: AnyHttpUrl = AnyHttpUrl("https://router.project-osrm.org")
    geocoding_user_agent: str = "RescueRouteAI-demo/1.0"
    # ISO 3166-1 alpha-2 codes, comma-separated; limits geocoding results to these countries.
    geocoding_country_codes: str = "us"

    # --- Service area (simulated providers) and agent tools -------------------
    demo_region_name: str = "Springfield, Massachusetts"
    demo_region_lat: float = Field(default=42.1015, ge=-90, le=90)
    demo_region_lon: float = Field(default=-72.5898, ge=-180, le=180)
    demo_region_timezone: str = "America/New_York"
    demo_region_radius_km: float = Field(default=40.0, gt=0, le=500)
    demo_provider_count: int = Field(default=120, ge=10, le=5000)
    currency: str = Field(default="USD", pattern=r"^[A-Z]{3}$")
    emergency_number: str = "911"
    quote_ttl_seconds: int = Field(default=300, ge=30, le=3600)
    tool_timeout_seconds: float = Field(default=8.0, gt=0, le=60)

    # --- Location intelligence and provider matching --------------------------
    # Places farther than DEMO_REGION_RADIUS_KM + this margin from the region centre are outside the service area.
    service_area_margin_km: float = Field(default=25.0, ge=0, le=500)
    routing_timeout_seconds: float = Field(default=4.0, gt=0, le=30)
    # The nearest eligible providers (straight line) that get a road route; the rest are not ranked.
    routing_candidates: int = Field(default=10, ge=1, le=50)
    # Ranking weights (any non-negative numbers; normalised to sum to 1).
    ranking_weight_eta: float = Field(default=0.40, ge=0, le=100)
    ranking_weight_distance: float = Field(default=0.25, ge=0, le=100)
    ranking_weight_rating: float = Field(default=0.20, ge=0, le=100)
    ranking_weight_affordability: float = Field(default=0.15, ge=0, le=100)
    # How long a GPS location-sharing link stays usable.
    location_link_ttl_seconds: int = Field(default=900, ge=60, le=3600)

    # --- Dispatch ---------------------------------------------------------------
    # Simulated providers move bookings along ASSIGNED → EN_ROUTE → ARRIVED → IN_PROGRESS → COMPLETED.
    dispatch_simulation: bool = True
    # Seconds between the simulated non-driving steps (assigning, starting work, finishing).
    dispatch_step_seconds: int = Field(default=30, ge=1, le=3600)
    # Driving time is the quoted ETA multiplied by this (0.1: a 30-minute ETA arrives after 3 minutes).
    dispatch_time_scale: float = Field(default=0.1, gt=0, le=1)

    # --- Feature flags and limits --------------------------------------------
    demo_mode: bool = True
    enable_sms: bool = False
    enable_human_handoff: bool = False
    human_handoff_number: str | None = None
    # Browser calls: talk to the agent from the website's microphone (no phone needed). Public, so they are
    # bounded: a shorter time limit, a per-address limit, the daily call budget, and optionally an access code.
    enable_web_calls: bool = True
    web_call_max_seconds: int = Field(default=300, ge=30, le=3600)
    web_call_rate_limit: int = Field(default=5, ge=1, le=1000)  # per client address per CALLER_RATE_WINDOW_SECONDS
    web_call_access_code: SecretStr | None = None  # if set, visitors must enter it to start a call
    # Outbound trigger: the system rings a phone and connects it to the agent (for callers who cannot
    # dial the Twilio number, for example an international call). Only numbers on the allowlist can be
    # rung, so a leaked operator token cannot be used to call premium-rate numbers.
    enable_outbound_calls: bool = False
    outbound_call_allowlist: str = ""  # comma-separated E.164 numbers
    max_call_duration_seconds: int = Field(default=600, ge=30, le=3600)
    # Calls beyond this are answered with a "lines busy" message (per backend process).
    max_concurrent_calls: int = Field(default=10, ge=1, le=500)
    # Repeated calls from one number within the window are answered with a short message (abuse/cost guard).
    caller_rate_limit: int = Field(default=6, ge=1, le=1000)
    caller_rate_window_seconds: int = Field(default=600, ge=10, le=86_400)
    # Seconds before the end of MAX_CALL_DURATION_SECONDS when the agent is asked to wrap up.
    call_wrap_up_seconds: int = Field(default=45, ge=10, le=300)
    # Silence handling: after this many seconds with neither party speaking the
    # agent checks in; after INACTIVITY_MAX_PROMPTS check-ins it says goodbye.
    inactivity_prompt_seconds: int = Field(default=12, ge=5, le=120)
    inactivity_max_prompts: int = Field(default=2, ge=1, le=5)
    session_ttl_seconds: int = Field(default=3600, ge=60, le=86_400)

    # --- Cost controls, retention and hardening (Phase 11) ----------------------
    # Calls answered per UTC day across all replicas; later callers hear a short message (0 = no limit).
    max_calls_per_day: int = Field(default=200, ge=0, le=100_000)
    # Texts sent per UTC day; later texts are recorded as failed with "daily_limit" (0 = no limit).
    max_sms_per_day: int = Field(default=50, ge=0, le=100_000)
    # Personal data from calls older than this is removed (0 = keep everything; development only).
    data_retention_days: int = Field(default=30, ge=0, le=3650)
    # Failed operator-token attempts allowed per client address and window before answering 429.
    operator_auth_failure_limit: int = Field(default=20, ge=1, le=10_000)
    operator_auth_failure_window_seconds: int = Field(default=600, ge=10, le=86_400)
    # Database statements slower than this are logged (without parameters).
    slow_query_ms: int = Field(default=250, ge=1, le=60_000)

    # ------------------------------------------------------------------ validators
    @field_validator("log_level", mode="before")
    @classmethod
    def _upper_log_level(cls, value: object) -> object:
        return value.upper() if isinstance(value, str) else value

    @field_validator(
        "google_api_key",
        "anthropic_api_key",
        "twilio_account_sid",
        "twilio_auth_token",
        "twilio_phone_number",
        "twilio_webhook_shared_key",
        "caller_key_secret",
        "public_base_url",
        "dashboard_token",
        "human_handoff_number",
        "web_call_access_code",
        "gemini_vad_silence_ms",
        "gemini_vad_end_sensitivity",
        mode="before",
    )
    @classmethod
    def _blank_is_none(cls, value: object) -> object:
        """Treat ``KEY=`` (empty) the same as an unset variable."""
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("database_url", mode="before")
    @classmethod
    def _async_driver(cls, value: object) -> object:
        """Accept ``postgresql://`` URLs and switch them to the asyncpg driver."""
        raw = value.get_secret_value() if isinstance(value, SecretStr) else value
        if isinstance(raw, str):
            raw = raw.strip()
            for prefix in ("postgres://", "postgresql://", "postgresql+psycopg://"):
                if raw.startswith(prefix):
                    return "postgresql+asyncpg://" + raw[len(prefix) :]
        return raw

    @field_validator("public_base_url")
    @classmethod
    def _public_url_is_origin(cls, value: AnyHttpUrl | None) -> AnyHttpUrl | None:
        if value is None:
            return None
        if value.path not in (None, "", "/") or value.query or value.fragment:
            raise ValueError("PUBLIC_BASE_URL must be an origin such as https://example.com, with no path")
        return value

    @field_validator("twilio_account_sid")
    @classmethod
    def _sid_shape(cls, value: str | None) -> str | None:
        if value is not None and not (value.startswith("AC") and len(value) == 34):
            raise ValueError("TWILIO_ACCOUNT_SID must start with 'AC' and be 34 characters long")
        return value

    @field_validator("twilio_phone_number", "human_handoff_number")
    @classmethod
    def _e164(cls, value: str | None) -> str | None:
        if value is not None:
            if not is_e164(value):
                raise ValueError("phone numbers must use E.164 format, for example +15551234567")
        return value

    @field_validator("outbound_call_allowlist")
    @classmethod
    def _allowlist(cls, value: str) -> str:
        bad = [n for n in (x.strip() for x in value.split(",")) if n and not is_e164(n)]
        if bad:
            raise ValueError("OUTBOUND_CALL_ALLOWLIST must list E.164 numbers, for example +15551234567,+919812345678")
        return value

    @field_validator("dashboard_token")
    @classmethod
    def _token_strength(cls, value: SecretStr | None) -> SecretStr | None:
        if value is not None and len(value.get_secret_value()) < MIN_DASHBOARD_TOKEN_LENGTH:
            raise ValueError(
                f"DASHBOARD_TOKEN must be at least {MIN_DASHBOARD_TOKEN_LENGTH} characters; "
                'generate one with: python -c "import secrets; print(secrets.token_urlsafe(32))"'
            )
        return value

    @model_validator(mode="after")
    def _production_requirements(self) -> Settings:
        """Refuse to start a non-development deployment with missing essentials."""
        if self.app_env in ("staging", "production"):
            missing = [name for name in self.missing_for("voice") + self.missing_for("dashboard")]
            if missing:
                raise ValueError(f"{self.app_env} requires: {', '.join(sorted(set(missing)))}")
            if self.public_base_url and self.public_base_url.scheme != "https":
                raise ValueError("PUBLIC_BASE_URL must use https outside development")
        if self.enable_outbound_calls and not self.outbound_numbers:
            raise ValueError("ENABLE_OUTBOUND_CALLS=true requires OUTBOUND_CALL_ALLOWLIST")
        if self.enable_human_handoff and not self.human_handoff_number:
            raise ValueError("ENABLE_HUMAN_HANDOFF=true requires HUMAN_HANDOFF_NUMBER")
        if sum(self.ranking_weights.values()) <= 0:
            raise ValueError("At least one RANKING_WEIGHT_* must be greater than 0")
        return self

    # ------------------------------------------------------------------ helpers
    @property
    def frontend_origins(self) -> list[str]:
        return [o.strip().rstrip("/") for o in self.frontend_origin.split(",") if o.strip()]

    @property
    def outbound_numbers(self) -> frozenset[str]:
        """The numbers the outbound trigger may ring (validated E.164)."""
        numbers = {n.strip() for n in self.outbound_call_allowlist.split(",") if n.strip()}
        return frozenset(n for n in numbers if is_e164(n))

    @property
    def identity_pepper(self) -> bytes:
        """Secret used for keyed hashes of caller numbers."""
        for secret in (self.caller_key_secret, self.twilio_auth_token):
            if secret is not None:
                return secret.get_secret_value().encode()
        return b"rescueroute-dev"

    @property
    def ranking_weights(self) -> dict[str, float]:
        """The four ranking weights as given (not yet normalised)."""
        return {
            "eta": self.ranking_weight_eta,
            "distance": self.ranking_weight_distance,
            "rating": self.ranking_weight_rating,
            "affordability": self.ranking_weight_affordability,
        }

    @property
    def service_area_km(self) -> float:
        """Maximum distance from the region centre that is served."""
        return self.demo_region_radius_km + self.service_area_margin_km

    @property
    def public_origin(self) -> str | None:
        """``PUBLIC_BASE_URL`` without a trailing slash."""
        return str(self.public_base_url).rstrip("/") if self.public_base_url else None

    @property
    def public_ws_origin(self) -> str | None:
        """The ``wss://`` (or ``ws://``) origin Twilio Media Streams must connect to."""
        origin = self.public_origin
        if origin is None:
            return None
        if origin.startswith("https://"):
            return "wss://" + origin[len("https://") :]
        return "ws://" + origin[len("http://") :]

    def missing_for(self, feature: Literal["voice", "gemini", "sms", "dashboard"]) -> list[str]:
        """Names (never values) of variables a feature still needs."""
        required: dict[str, list[tuple[str, object]]] = {
            "gemini": [("GOOGLE_API_KEY", self.google_api_key), ("GEMINI_LIVE_MODEL", self.gemini_live_model)],
            "voice": [
                ("TWILIO_ACCOUNT_SID", self.twilio_account_sid),
                ("TWILIO_AUTH_TOKEN", self.twilio_auth_token),
                ("TWILIO_PHONE_NUMBER", self.twilio_phone_number),
                ("PUBLIC_BASE_URL", self.public_base_url),
                ("GOOGLE_API_KEY", self.google_api_key),
            ],
            "sms": [
                ("TWILIO_ACCOUNT_SID", self.twilio_account_sid),
                ("TWILIO_AUTH_TOKEN", self.twilio_auth_token),
                ("TWILIO_PHONE_NUMBER", self.twilio_phone_number),
            ],
            "dashboard": [("DASHBOARD_TOKEN", self.dashboard_token)],
        }
        return [name for name, value in required[feature] if not value]

    @property
    def text_ai_provider(self) -> Literal["claude", "gemini"] | None:
        """The provider behind the copilot and call reviews, or None when none is configured."""
        if self.ai_provider == "off":
            return None
        if self.ai_provider == "claude":
            return "claude" if self.anthropic_api_key else None
        if self.ai_provider == "gemini":
            return "gemini" if self.google_api_key else None
        if self.anthropic_api_key:
            return "claude"
        return "gemini" if self.google_api_key else None

    def feature_report(self) -> dict[str, dict[str, object]]:
        """Which features are configured. Lists missing variable names only."""
        report: dict[str, dict[str, object]] = {}
        for feature in ("gemini", "voice", "sms", "dashboard"):
            missing = self.missing_for(feature)  # type: ignore[arg-type]
            enabled = self.enable_sms if feature == "sms" else True
            report[feature] = {"enabled": enabled, "configured": not missing, "missing": missing}
        provider = self.text_ai_provider
        report["ai"] = {
            "enabled": self.ai_provider != "off" and (self.enable_copilot or self.enable_call_review),
            "configured": provider is not None,
            "missing": [] if provider else ["ANTHROPIC_API_KEY or GOOGLE_API_KEY"],
        }
        return report


@lru_cache
def get_settings() -> Settings:
    """Process-wide settings, loaded once. Tests clear the cache to reload."""
    return Settings()
