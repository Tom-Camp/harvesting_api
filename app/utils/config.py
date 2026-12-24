from pydantic import computed_field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # Only "development" unlocks dev-only tooling (scripts/seed_dev_data.py); defaults to fail closed.
    environment: str = "production"

    # Serves /docs, /redoc and /openapi.json. Off by default, so that production doesn't publish them.
    docs_enabled: bool = False

    cors_origins: list[str] | None = None
    postgres_user: str
    postgres_password: str
    postgres_db: str
    postgres_host: str = "localhost"
    postgres_port: int = 5432

    anthropic_api_key: str

    github_token: str
    github_repo: str

    resend_api_key: str = ""
    resend_from_email: str = "noreply@harvesting.food"
    app_base_url: str = "http://localhost:8000"

    admin_email: str | None = None

    jwt_secret: str
    jwt_algorithm: str = "HS256"
    jwt_expire_minutes: int = 60

    # Turn off only where many requests legitimately share one IP or user, such as end-to-end tests.
    rate_limit_enabled: bool = True

    log_level: str = "INFO"
    json_logs: bool = False

    @computed_field  # type: ignore[prop-decorator]
    @property
    def database_url(self) -> str:
        return (
            f"postgresql+asyncpg://{self.postgres_user}:{self.postgres_password}"
            f"@{self.postgres_host}:{self.postgres_port}/{self.postgres_db}"
        )


settings = Settings()
