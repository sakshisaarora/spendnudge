from pathlib import Path

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore", hide_input_in_errors=True
    )

    webhook_secret: SecretStr
    dedupe_hmac_key: SecretStr
    db_path: Path = Path("data/app.db")

    telegram_bot_token: SecretStr | None = None
    telegram_chat_id: int | None = None
    llm_api_key: SecretStr | None = None
    llm_model: str = "gemini-3.5-flash-lite"
    llm_timeout_seconds: float = Field(default=10.0, gt=0)
    # Free tier by default; set the paid per-million-token prices to log real cost.
    llm_price_input_usd_per_m: float = Field(default=0.0, ge=0)
    llm_price_output_usd_per_m: float = Field(default=0.0, ge=0)

    large_spend_rupees: int = Field(default=1000, gt=0)
    late_night_start_hour: int = Field(default=23, ge=0, le=23)
    late_night_end_hour: int = Field(default=4, ge=0, le=23)
    # IST hour; before the late-night window so the report can still nudge.
    daily_report_hour: int = Field(default=22, ge=0, le=23)

    own_names: list[str] = Field(default_factory=list)
    own_vpas: list[str] = Field(default_factory=list)
    # Last-4 digits -> label (e.g. {"1234": "hdfc_savings"}); digits live only in .env, never in the DB.
    account_labels: dict[str, str] = Field(default_factory=dict)

    @field_validator("webhook_secret", "dedupe_hmac_key")
    @classmethod
    def _strong_secret(cls, value: SecretStr) -> SecretStr:
        if len(value.get_secret_value()) < 16 or value.get_secret_value() == "change-me":
            raise ValueError("must be at least 16 characters and not the example value")
        return value

    @field_validator("account_labels")
    @classmethod
    def _labels_without_digits(cls, value: dict[str, str]) -> dict[str, str]:
        for last4, label in value.items():
            if not (last4.isdigit() and 3 <= len(last4) <= 4):
                raise ValueError(f"account key must be the last 3-4 digits, got {last4!r}")
            if not label or any(ch.isdigit() for ch in label):
                raise ValueError(f"account label must be non-empty and digit-free, got {label!r}")
        return value
