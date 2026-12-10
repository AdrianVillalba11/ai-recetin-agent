"""Configuración leída de variables de entorno o del archivo .env."""

from pydantic import SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # ── Modelo de lenguaje ──────────────────────────────────────────────────
    anthropic_api_key: SecretStr = SecretStr("")  # SecretStr evita que salga en logs
    model_recipe: str = "claude-sonnet-5-5"
    model_matching: str = "claude-haiku-5-5"

    # ── Seguridad del pago ──────────────────────────────────────────────────
    # Solo el valor "false" desactiva la demo. Ante la duda, no se cobra.
    demo_mode: bool = True

    @field_validator("demo_mode", mode="before")
    @classmethod
    def _safe_demo_mode(cls, value: object) -> bool:
        return str(value).strip().lower() != "false"
