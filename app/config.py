from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file='.env', extra='ignore')
    api_key: SecretStr = Field(min_length=24)
    cors_origins: str = ''
    navigation_timeout_ms: int = Field(45000, ge=5000, le=90000)
    result_timeout_seconds: int = Field(30, ge=5, le=60)
    queue_timeout_seconds: int = Field(3, ge=1, le=15)
    cache_ttl_seconds: int = Field(600, ge=60, le=600)
    cache_max_entries: int = Field(256, ge=1, le=1000)
    block_heavy_resources: bool = True
    chrome_sandbox: bool = True
    request_interval_seconds: float = Field(3, ge=1, le=60)
    challenge_cooldown_seconds: int = Field(300, ge=60, le=3600)
    shalom_url: str = 'https://shalom.com.pe/rastrea'

settings = Settings()
