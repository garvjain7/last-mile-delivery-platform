
from sqlalchemy.ext.asyncio import (
    create_async_engine,
    async_sessionmaker,
)
from sqlalchemy.engine import make_url

from app.core.config import settings


# Read the database URL
database_url = make_url(settings.DATABASE_URL)

# Convert Neon SSL parameters for asyncpg
query_params = dict(database_url.query)

sslmode = query_params.pop("sslmode", None)
query_params.pop("channel_binding", None)

if sslmode in ("require", "verify-ca", "verify-full"):
    query_params["ssl"] = "require"

# Rebuild the URL with asyncpg-compatible parameters
database_url = database_url.set(
    drivername="postgresql+asyncpg",
    query=query_params,
)

engine = create_async_engine(
    database_url,
    pool_pre_ping=True,
)

AsyncSessionLocal = async_sessionmaker(
    bind=engine,
    expire_on_commit=False,
)
