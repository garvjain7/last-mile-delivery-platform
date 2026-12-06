# Configuration settings loader for Control Tower service.
# Loads environment variables once per-service into a structured config object.

import os
from dotenv import load_dotenv
from pydantic import BaseModel

load_dotenv()

class ControlTowerConfig(BaseModel):
    """Runtime settings for the Redis-only Control Tower process."""
    env: str = os.getenv("ENV", "development")
    redis_url: str = os.getenv("REDIS_URL", "redis://localhost:6379")
    jwt_secret_key: str = os.getenv("JWT_SECRET_KEY", "supersecretkey_change_in_production")
    jwt_algorithm: str = os.getenv("JWT_ALGORITHM", "HS256")
    allowed_origins_raw: str = os.getenv(
        "CONTROL_TOWER_ALLOWED_ORIGINS",
        "http://localhost:8000,http://127.0.0.1:8000",
    )
    stale_after_seconds: int = int(os.getenv("CONTROL_TOWER_STALE_AFTER_SECONDS", "60"))
    stale_poll_seconds: int = int(os.getenv("CONTROL_TOWER_STALE_POLL_SECONDS", "10"))
    consumer_min_idle_ms: int = int(os.getenv("CONTROL_TOWER_CONSUMER_MIN_IDLE_MS", "30000"))

    @property
    def allowed_origins(self) -> frozenset[str]:
        return frozenset(origin.strip().rstrip("/") for origin in self.allowed_origins_raw.split(",") if origin.strip())

config = ControlTowerConfig()

if config.env == "production" and config.jwt_secret_key == "supersecretkey_change_in_production":
    raise RuntimeError("FATAL: JWT_SECRET_KEY must match Core API and must not use the development default.")
