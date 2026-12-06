# Configuration settings loader for Routing Worker service.
# Loads environment variables once per-service into a structured config object.

import os
from dotenv import load_dotenv
from pydantic import BaseModel, Field

load_dotenv()

class RoutingWorkerConfig(BaseModel):
    """Configuration properties for Routing Worker service."""
    database_url: str = os.getenv("DATABASE_URL", "")
    redis_url: str = os.getenv("REDIS_URL", "redis://localhost:6379")
    osrm_url: str = os.getenv("OSRM_URL", "http://localhost:5000")
    vroom_url: str = os.getenv("VROOM_URL", "http://localhost:3000")
    driver_location_max_age_seconds: int = int(os.getenv("DRIVER_LOCATION_MAX_AGE_SECONDS", "60"))
    default_stop_service_seconds: int = Field(
        default_factory=lambda: int(os.getenv("DEFAULT_STOP_SERVICE_SECONDS", "180")),
        gt=0,
    )

config = RoutingWorkerConfig()

if not config.database_url.strip():
    raise RuntimeError("DATABASE_URL is required for the Routing Worker service")
