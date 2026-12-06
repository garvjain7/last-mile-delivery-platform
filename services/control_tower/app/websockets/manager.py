"""Connection-safe WebSocket fan-out for Control Tower state deltas."""

import asyncio
import logging

from fastapi import WebSocket, WebSocketDisconnect

logger = logging.getLogger(__name__)


class FleetConnectionManager:
    def __init__(self) -> None:
        self._connections: set[WebSocket] = set()
        self._delivery_lock = asyncio.Lock()

    async def connect(self, websocket: WebSocket, snapshot_provider) -> None:
        await websocket.accept()
        async with self._delivery_lock:
            self._connections.add(websocket)
            await websocket.send_json(await snapshot_provider())

    def disconnect(self, websocket: WebSocket) -> None:
        self._connections.discard(websocket)

    async def broadcast(self, message: dict) -> None:
        async with self._delivery_lock:
            connections = tuple(self._connections)
            if not connections:
                return
            results = await asyncio.gather(
                *(asyncio.wait_for(connection.send_json(message), timeout=5) for connection in connections),
                return_exceptions=True,
            )
            for connection, result in zip(connections, results):
                if isinstance(result, BaseException):
                    logger.info("Removing disconnected Control Tower socket: %s", type(result).__name__)
                    self.disconnect(connection)


manager = FleetConnectionManager()
