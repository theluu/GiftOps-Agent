from pathlib import Path

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=ROOT / ".env", extra="ignore")

    openai_api_key: SecretStr = SecretStr("")
    model_fast: str = "gpt-6-luna"
    model_smart: str = "gpt-6.1-terra"
    model_embed: str = "text-embedding-3-small"
    anthropic_api_key: SecretStr = SecretStr("")
    gemini_api_key: SecretStr = SecretStr("")
    judge_provider: str = "anthropic"  # used first when both keys are set
    judge_model_anthropic: str = "claude-haiku-5-5"
    judge_model_gemini: str = "gemini-3.5-flash-lite"
    daily_budget_usd: float = 2
    prompt_version: str = "v1"
    langfuse_public_key: str = ""
    langfuse_secret_key: SecretStr = SecretStr("")
    langfuse_base_url: str = "https://cloud.langfuse.com"
    postgres_password: SecretStr = SecretStr("")
    database_url: str = ""
    mcp_url: str = "http://127.0.0.1:8091/mcp"
    mcp_read_token: SecretStr
    mcp_write_token: SecretStr
    staff_key: SecretStr
    shop_backend: str = "postgres"
    minutes_per_ticket: float = 6

    @property
    def dsn(self) -> str:
        return self.database_url or (
            f"postgresql://giftops:{self.postgres_password.get_secret_value()}@127.0.0.1:5439/giftops"
        )


settings = Settings()


def prompt(name: str, version: str = "v1") -> str:
    return (ROOT / "prompts" / f"{name}.{version}.md").read_text()
