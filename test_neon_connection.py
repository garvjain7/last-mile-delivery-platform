
import asyncio
from sqlalchemy import text
from app.core.database import engine


async def main():
    try:
        async with engine.connect() as connection:
            result = await connection.execute(text("SELECT 1"))
            print("DATABASE CONNECTION SUCCESSFUL!")
            print("Query result:", result.scalar())

    except Exception as error:
        print("DATABASE CONNECTION FAILED!")
        print("Error type:", type(error).__name__)
        print("Error details:", str(error))

    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
