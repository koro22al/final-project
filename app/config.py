from pydantic_settings import BaseSettings, SettingsConfigDict
from pydantic import Field


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")
    database_url: str
    calendar_base_url: str = "http://localhost:9000"
    sweep_seconds: float = Field(default=2, gt=0)


settings = Settings()