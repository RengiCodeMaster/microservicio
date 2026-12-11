from decimal import Decimal

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    APP_NAME: str = "usd-deposit-service"
    ENV: str = "development"
    PORT: int = 8000
    LOG_LEVEL: str = "INFO"

    LOGSTASH_ENABLED: bool = False
    LOGSTASH_HOST: str = "logstash"
    LOGSTASH_PORT: int = 50000
    LOGSTASH_TIMEOUT_SEC: float = 1.0

    # Seguridad e Interoperabilidad (SPEC-11)
    CORS_ALLOWED_ORIGINS: str = ""
    DOCS_ENABLED: bool | None = None
    RATE_LIMIT_ENABLED: bool = True
    RATE_LIMIT_REQUESTS_PER_MIN: int = 120
    TRUSTED_PROXY_HEADERS: bool = False
    MODSEC_RULE_ENGINE: str = "On"

    DATABASE_URL: str = "sqlite+aiosqlite:///./deposits.db"

    ACCOUNTS_SERVICE_URL: str = "http://localhost:8081"
    ACCOUNTS_SERVICE_TIMEOUT_SEC: float = 5.0

    DAILY_LIMIT_USD: Decimal = Decimal("20000.00")
    AML_THRESHOLD_USD: Decimal = Decimal("10000.00")
    MIN_DEPOSIT_USD: Decimal = Decimal("1.00")
    MAX_DIGITAL_DEPOSIT_USD: Decimal = Decimal("5000.00")
    MAX_BRANCH_DEPOSIT_USD: Decimal = Decimal("50000.00")

    @field_validator("DOCS_ENABLED", mode="before")
    @classmethod
    def _empty_str_to_none(cls, value):
        if value == "":
            return None
        return value

    @property
    def cors_origins_list(self) -> list[str]:
        origins = [origin.strip() for origin in self.CORS_ALLOWED_ORIGINS.split(",") if origin.strip()]
        if self.ENV.lower() == "production":
            return [origin for origin in origins if origin != "*"]
        return origins if origins else ["*"]

    @property
    def docs_active(self) -> bool:
        if self.DOCS_ENABLED is not None:
            return self.DOCS_ENABLED
        return self.ENV.lower() != "production"


settings = Settings()
