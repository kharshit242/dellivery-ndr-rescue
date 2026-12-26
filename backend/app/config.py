from __future__ import annotations

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=(".env", "../.env"), env_file_encoding="utf-8", extra="ignore")

    environment: str = "development"  # development | production
    database_url: str = "sqlite+aiosqlite:///./dev.db"

    # Provider routing ("gemini" or "nvidia_nim")
    llm_primary_provider: str = "gemini"

    # Gemini Paid Tier 1
    gemini_api_key: str = ""
    gemini_model: str = "gemini-3.5-flash-lite"
    gemini_use_vertexai: bool = True
    google_cloud_project: str = ""
    google_cloud_location: str = "global"

    # NVIDIA NIM
    nvidia_nim_api_key: str = ""
    nvidia_nim_base_url: str = "https://integrate.api.nvidia.com/v1"
    nvidia_nim_model: str = "nvidia/nemotron-3.5-super-vl-120b-a12b"
    usd_to_inr_rate: float = 92.5

    # TMS Sandbox & Security
    tms_base_url: str = "https://d2fx6o52qv8n2b.cloudfront.net"
    tms_api_key: str = ""
    tms_webhook_secret: str = ""
    tms_rate_limit_per_min: float = 24.0
    tms_poll_interval_seconds: int = 60
    cors_allowed_origins: str = "https://dellivery-ndr-rescue-xi.vercel.app,http://localhost:3000,http://127.0.0.1:3000"

    # Ops Auth & At-Rest Encryption (AUD-01, AUD-13)
    app_secret_key: str = "dev-insecure-change-me-in-production"
    ops_admin_email: str = "fatima@dellivery.in"
    ops_admin_password: str = "DelliveryOps@2026"
    ops_admin_name: str = "Fatima (NDR Desk)"
    ops_token_ttl_hours: int = 12

    # Rate Limiting & Request Caps (AUD-20)
    rate_limit_requests_per_min: int = 120
    max_request_body_bytes: int = 65536  # 64 KB max JSON payload

    # Flags
    enable_eval_hooks: bool = True
    enable_background_poller: bool = True
    auto_start_outreach: bool = False
    outreach_quiet_start_hour_ist: int = 21
    outreach_quiet_end_hour_ist: int = 9
    reminder_delay_minutes: int = 15


@lru_cache
def get_settings() -> Settings:
    return Settings()
