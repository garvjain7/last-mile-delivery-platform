
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    DATABASE_URL: str
    REDIS_URL: str = "redis://localhost:6379/0"
    OSRM_PREVIEW_MAX_LOCATIONS: int = 31

    # Temporary public OSRM server for development
    OSRM_URL: str = "https://router.project-osrm.org"

    VROOM_BINARY_PATH: str = "vroom.exe"
    VROOM_WSL_BINARY_PATH: str = "/home/vidhi_bali/vroom/bin/vroom"
    VROOM_OSRM_HOST: str = "127.0.0.1"
    VROOM_OSRM_PORT: int = 5000

    model_config = SettingsConfigDict(
        env_file=".env",
        extra="ignore",
    )


settings = Settings()
