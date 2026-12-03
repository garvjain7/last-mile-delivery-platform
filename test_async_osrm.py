
import asyncio
import httpx


async def main():
    url = (
        "https://router.project-osrm.org/"
        "table/v1/driving/"
        "81.508,21.1572;81.5174,21.153;81.525,21.160"
    )

    params = {"annotations": "distance,duration"}

    try:
        async with httpx.AsyncClient(timeout=20) as client:
            response = await client.get(url, params=params)
            print("HTTP status:", response.status_code)
            print("OSRM status:", response.json().get("code"))

    except Exception as error:
        print("Error type:", type(error).__name__)
        print("Error details:", error)


if __name__ == "__main__":
    asyncio.run(main())
