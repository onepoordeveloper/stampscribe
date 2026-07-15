from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict

SECONDS_PER_HOUR = 3600


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="STAMPSCRIBE_")

    redis_url: str = "redis://localhost:6379/0"

    s3_endpoint_url: str = "http://localhost:9000"
    s3_access_key: str = "minioadmin"
    s3_secret_key: str = "minioadmin"
    s3_bucket: str = "stampscribe"

    whisper_model: str = "small"
    whisper_compute_type: str = "int8"

    # Chunking: aim for 5-minute chunks cut at silences, never exceed 10 minutes.
    chunk_target_seconds: float = 300.0
    chunk_max_seconds: float = 600.0
    chunk_min_seconds: float = 30.0

    max_upload_bytes: int = 500 * 1024 * 1024
    max_duration_seconds: float = 2 * SECONDS_PER_HOUR
    job_ttl_seconds: int = 7 * 24 * 3600

    task_max_retries: int = 3
    # Must exceed worst-case chunk processing time so slow tasks aren't redelivered early.
    visibility_timeout_seconds: int = 1800


@lru_cache
def get_settings() -> Settings:
    return Settings()
