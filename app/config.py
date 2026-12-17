from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "sqlite:///./data/dev.db"
    app_tz: str = "UTC"
    cf_access_team_domain: str | None = None
    cf_access_aud: str | None = None
    # Container name of this app's Tailscale sidecar; its tailnet users pass the access check without an Access token
    tailnet_proxy_host: str | None = None
    # Blank hides logging with Claude
    anthropic_api_key: str | None = None
    anthropic_model: str = "claude-opus-5-5"
    # USDA FoodData Central key for barcode lookups (free from api.data.gov); blank uses Open Food Facts alone
    fdc_api_key: str | None = None


@lru_cache
def get_settings() -> Settings:
    return Settings()
