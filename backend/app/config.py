from __future__ import annotations

from functools import lru_cache
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=(".env", "../.env"), env_file_encoding="utf-8", extra="ignore")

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
    nvidia_nim_reasoning_effort: str = "low"  # none | low | high (keeps /api/eval/* fast)
    usd_to_inr_rate: float = 92.5

    # TMS Sandbox
    tms_base_url: str = "https://d2fx6o52qv8n2b.cloudfront.net"
    tms_api_key: str = ""
    tms_rate_limit_per_min: float = 24.0
    tms_poll_interval_seconds: int = 60

    # Flags
    enable_eval_hooks: bool = True
    enable_background_poller: bool = True
    reminder_delay_minutes: int = 15


@lru_cache
def get_settings() -> Settings:
    return Settings()