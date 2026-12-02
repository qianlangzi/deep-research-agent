from pathlib import Path
from typing import Literal

from pydantic import Field, HttpUrl, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", env_prefix="RESEARCH_", env_ignore_empty=True, extra="ignore"
    )

    mode: Literal["demo", "live"] = "demo"
    data_dir: Path = Path("data")
    access_token: SecretStr | None = None
    model_url: HttpUrl = HttpUrl("https://api.openai.com/v1/chat/completions")
    model_name: str = ""
    model_key: SecretStr | None = None
    tavily_key: SecretStr | None = None
    max_steps: int = Field(90, ge=1, le=300)
    max_output_tokens: int = Field(16000, ge=600, le=100000)
    max_seconds: float = Field(240, gt=0, le=900)
    call_timeout: float = Field(20, gt=0, le=60)
    repair_rounds: int = Field(1, ge=0, le=2)
    concurrency: int = Field(6, ge=1, le=16)
    run_slots: int = Field(2, ge=1, le=8)

    @model_validator(mode="after")
    def check_credentials(self):
        if self.access_token and len(self.access_token.get_secret_value()) < 32:
            raise ValueError("RESEARCH_ACCESS_TOKEN must contain at least 32 characters")
        if self.mode == "live" and not all(
            [self.access_token, self.model_name.strip(), self.model_key, self.tavily_key]
        ):
            raise ValueError("live mode requires access token, model name/key and Tavily key")
        return self
