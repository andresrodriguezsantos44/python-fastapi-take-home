from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "postgresql://postgres:postgres@localhost:5433/coffee"

    # API only, in seconds where not stated otherwise. The loader has no time limits.
    db_pool_size: int = 10
    db_pool_timeout: float = 3
    db_statement_timeout: float = 5


settings = Settings()
