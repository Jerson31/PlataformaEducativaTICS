from pathlib import Path

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_DIR = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="TEAMPROOF_",
        env_file=PROJECT_DIR / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
        populate_by_name=True,
        hide_input_in_errors=True,
    )

    sqlite_path: Path = Path("teamproof.db")
    session_secret: SecretStr | None = None
    secure_cookies: bool = True
    demo_password: SecretStr | None = None
    openai_api_key: SecretStr | None = Field(default=None, validation_alias="OPENAI_API_KEY")
    openai_model: str = Field(default="gpt-4.1-mini", validation_alias="OPENAI_MODEL")
    pdf_max_mb: int = Field(default=10, ge=1, le=30)
    pdf_max_pages: int = Field(default=20, ge=1, le=100)
    evidence_dir: Path = Path("data/evidence")
    evidence_max_mb: int = Field(default=10, ge=1, le=30)
    telegram_bot_token: SecretStr | None = Field(default=None, validation_alias="TELEGRAM_BOT_TOKEN")
    telegram_bot_username: str = Field(default="", validation_alias="TELEGRAM_BOT_USERNAME")
    internal_api_key: SecretStr | None = None
    internal_api_url: str = "http://127.0.0.1:8000"
    telegram_reminder_interval_seconds: int = Field(default=60, ge=1, le=3600, validation_alias="TELEGRAM_REMINDER_INTERVAL_SECONDS")

    @field_validator("evidence_dir")
    @classmethod
    def private_evidence_dir(cls, value: Path) -> Path:
        root = (PROJECT_DIR / value).resolve()
        public = (PROJECT_DIR / "app" / "static").resolve()
        if root.is_relative_to(public) or public.is_relative_to(root):
            raise ValueError("El directorio de evidencias debe estar separado de los archivos públicos.")
        return root

    @field_validator("session_secret")
    @classmethod
    def validate_session_secret(cls, value: SecretStr | None) -> SecretStr | None:
        if value is None or not value.get_secret_value().strip():
            return None
        if len(value.get_secret_value()) < 32:
            raise ValueError("La clave de sesión debe tener al menos 32 caracteres.")
        return value
