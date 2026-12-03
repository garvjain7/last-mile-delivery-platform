import unittest
from unittest.mock import AsyncMock, patch

from app.services.osrm_client import OSRMClient


class OSRMClientConnectivityTests(unittest.IsolatedAsyncioTestCase):
    async def test_direct_connectivity_check_bypasses_redis_cache(self):
        response = AsyncMock()
        response.raise_for_status = lambda: None
        response.json = lambda: {
            "code": "Ok",
            "distances": [[0, 100], [100, 0]],
            "durations": [[0, 10], [10, 0]],
        }

        class FakeAsyncClient:
            def __init__(self, timeout):
                self.timeout = timeout

            async def __aenter__(self):
                return self

            async def __aexit__(self, exc_type, exc_value, traceback):
                return False

            async def get(self, url, params):
                self.url = url
                self.params = params
                return response

        with (
            patch(
                "app.services.osrm_client.httpx.AsyncClient",
                FakeAsyncClient,
            ),
            patch(
                "app.services.osrm_client.get_cached_data",
                new=AsyncMock(side_effect=AssertionError("cache must not be used")),
            ) as cache_read,
            patch(
                "app.services.osrm_client.set_cached_data",
                new=AsyncMock(side_effect=AssertionError("cache must not be used")),
            ) as cache_write,
        ):
            await OSRMClient().check_connectivity(timeout_seconds=1.5)

        cache_read.assert_not_awaited()
        cache_write.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
