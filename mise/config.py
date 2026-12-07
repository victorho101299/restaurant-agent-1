from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """香港中小型獨立餐飲多租戶智能體中樞配置（支援零密鑰演示及國際/大中華主流大模型）。"""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    mise_database_url: str = "sqlite:///./data/mise.db"
    mise_llm_provider: Literal["auto", "demo", "anthropic", "openai", "gemini", "deepseek", "qwen"] = "auto"

    # 國際及香港常用主流大模型
    anthropic_api_key: str | None = None
    anthropic_model: str = "claude-3-5-sonnet-latest"

    openai_api_key: str | None = None
    openai_model: str = "gpt-4o-mini"
    openai_base_url: str = "https://api.openai.com/v1/chat/completions"

    gemini_api_key: str | None = None
    gemini_model: str = "gemini-2.5-flash"

    # 大中華區高性價比模型（可選）
    deepseek_api_key: str | None = None
    deepseek_model: str = "deepseek-chat"

    dashscope_api_key: str | None = None
    qwen_model: str = "qwen-plus"

    mise_max_agent_steps: int = 8
    mise_default_monthly_budget_usd: float = 220.0  # 單位：港幣 (HK$)
    mise_host: str = "0.0.0.0"
    mise_port: int = 8000

    # 獨立登入與角色隔離配置
    mise_founder_email: str = "founder@beishan.hk"
    mise_founder_name: str = "備膳創辦人"
    mise_founder_password: str = "founder-demo-pass"
    mise_default_owner_password: str = "owner-demo-pass"
    mise_session_ttl_hours: int = 24 * 7
    mise_show_demo_accounts: bool = True

    def configured_providers(self) -> list[str]:
        configured: list[str] = []
        if self.anthropic_api_key:
            configured.append("anthropic")
        if self.openai_api_key:
            configured.append("openai")
        if self.gemini_api_key:
            configured.append("gemini")
        if self.deepseek_api_key:
            configured.append("deepseek")
        if self.dashscope_api_key:
            configured.append("qwen")
        return configured

    def model_catalog(self) -> dict[str, str]:
        return {
            "anthropic": self.anthropic_model,
            "openai": self.openai_model,
            "gemini": self.gemini_model,
            "deepseek": self.deepseek_model,
            "qwen": self.qwen_model,
            "demo": "beishan-hk-sim-v1",
        }

    def resolve_provider(self, override: str | None = None) -> str:
        choice = (override or self.mise_llm_provider or "auto").lower()
        if choice != "auto":
            return choice
        if self.anthropic_api_key:
            return "anthropic"
        if self.openai_api_key:
            return "openai"
        if self.gemini_api_key:
            return "gemini"
        if self.deepseek_api_key:
            return "deepseek"
        if self.dashscope_api_key:
            return "qwen"
        return "demo"

    def ensure_sqlite_dir(self) -> None:
        if self.mise_database_url.startswith("sqlite:///"):
            raw_path = self.mise_database_url.removeprefix("sqlite:///")
            if raw_path and raw_path != ":memory:":
                Path(raw_path).parent.mkdir(parents=True, exist_ok=True)


@lru_cache
def get_settings() -> Settings:
    return Settings()
