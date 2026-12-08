"""Runtime configuration (environment variables prefixed ``SMB_``).

Defaults are chosen so that everything runs offline: a seeded local data directory, the
scripted mock LLM and a frozen demo clock that matches the fixture mailbox.
"""

from __future__ import annotations

import secrets
import tempfile
from datetime import datetime
from functools import cached_property, lru_cache
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

DEMO_NOW = "2026-03-02T08:30:00+01:00"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="SMB_", env_file=".env", extra="ignore")

    env: Literal["dev", "test", "prod"] = "dev"

    # --- business / data ----------------------------------------------------------------
    company_name: str = "Atelier Demo"
    company_email: str = "contact@atelier-demo.example.com"
    timezone: str = "Europe/Paris"
    data_dir: Path | None = None  # None -> a fresh temp dir per process
    seed_mailbox: bool = True
    # ISO datetime, or "now" for the wall clock. The fixture mailbox is dated March 2026.
    now: str = DEMO_NOW

    # --- MCP ------------------------------------------------------------------------------
    # Empty -> in-process server. Otherwise a streamable HTTP URL, e.g. http://mcp:8765/mcp
    mcp_url: str = ""
    # Shared HMAC secret for approval tokens. Must be set when the MCP server runs in another
    # process than the agent; in-process a random per-process secret is generated.
    approval_secret: SecretStr = SecretStr("")
    approval_ttl_s: int = 900

    # --- LLM ------------------------------------------------------------------------------
    llm_provider: str = "mock"  # mock | mock-injectable | openai | anthropic | gemini | vertex | mistral
    llm_model: str = ""
    llm_api_key: SecretStr = SecretStr("")  # optional generic key; provider-specific env vars also work
    llm_temperature: float = 0.0
    gcp_project: str = ""
    gcp_location: str = "global"
    price_table: Path | None = None  # JSON price table override (USD per million tokens)

    # --- budgets (per run) ------------------------------------------------------------------
    max_steps: int = Field(default=12, ge=1)
    max_tool_calls: int = Field(default=20, ge=1)
    max_total_tokens: int = Field(default=80_000, ge=1000)
    max_cost_usd: float = Field(default=0.50, ge=0)

    # --- API --------------------------------------------------------------------------------
    webhook_secret: SecretStr = SecretStr("")  # HMAC-SHA256 key or shared token for /webhooks/*
    api_token: SecretStr = SecretStr("")  # bearer token for /runs, /inbox, approvals
    cors_origins: str = ""

    @cached_property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)

    def current_time(self) -> datetime:
        if self.now.strip().lower() in ("", "now"):
            return datetime.now(self.tz)
        return datetime.fromisoformat(self.now).astimezone(self.tz)

    @cached_property
    def resolved_data_dir(self) -> Path:
        path = self.data_dir or Path(tempfile.mkdtemp(prefix="smb-agent-"))
        path.mkdir(parents=True, exist_ok=True)
        return path

    @cached_property
    def resolved_approval_secret(self) -> bytes:
        value = self.approval_secret.get_secret_value()
        if value:
            return value.encode()
        if self.mcp_url:
            # A remote server cannot verify tokens signed with a random local secret.
            raise RuntimeError("SMB_APPROVAL_SECRET must be set when SMB_MCP_URL points to a remote MCP server")
        return secrets.token_bytes(32)

    @property
    def is_dev(self) -> bool:
        return self.env in ("dev", "test")


@lru_cache
def get_settings() -> Settings:
    return Settings()
