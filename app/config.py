from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str
    upload_dir: Path = Path("data/uploads")
    max_upload_bytes: int = 20 * 1024 * 1024

    job_lease_seconds: int = 60
    job_retry_base_seconds: int = 5
    job_retry_cap_seconds: int = 300
    worker_poll_seconds: float = 1.0


settings = Settings()
