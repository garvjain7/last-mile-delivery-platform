import pytest

from services.routing_worker.app.consumers import orders_consumer, rescue_consumer


class FakeRedis:
    def __init__(self):
        self.actions = []
        self.xadd_count = 0
        self.fail_on_xadd_count = None

    async def xadd(self, stream, fields, **kwargs):
        self.xadd_count += 1
        self.actions.append(("xadd", stream, fields))
        if self.xadd_count == self.fail_on_xadd_count:
            raise ConnectionError("simulated Redis publication failure")
        return f"{self.xadd_count}-0"

    async def xack(self, stream, group, message_id):
        self.actions.append(("xack", stream, group, message_id))
        return 1


@pytest.mark.asyncio
async def test_dispatch_command_is_not_acked_until_all_route_events_publish(monkeypatch):
    redis_client = FakeRedis()
    redis_client.fail_on_xadd_count = 2

    async def committed_dispatch(_fields):
        return {
            "route_events": [{
                "event_id": "route-event", "event_type": "route.published", "stops": [],
            }],
            "completion": {
                "event_id": "dispatch-result", "event_type": "dispatch.optimize_completed",
                "assigned_order_ids": [], "unassigned_order_ids": [], "route_ids": [],
            },
        }

    monkeypatch.setattr(orders_consumer, "optimize_dispatch_request", committed_dispatch)
    fields = {"event_type": "dispatch.optimize_requested", "event_id": "request-1"}

    with pytest.raises(ConnectionError):
        await orders_consumer._handle_message(redis_client, "10-0", fields)
    assert not any(action[0] == "xack" for action in redis_client.actions)

    redis_client.fail_on_xadd_count = None
    await orders_consumer._handle_message(redis_client, "10-0", fields)
    assert redis_client.actions[-1] == ("xack", "orders_stream", "routing-workers", "10-0")


@pytest.mark.asyncio
async def test_rescue_request_is_not_acked_until_updated_route_is_published(monkeypatch):
    redis_client = FakeRedis()
    redis_client.fail_on_xadd_count = 1

    async def committed_rescue(_fields, _redis):
        return {
            "event_id": "updated-route", "event_type": "route.published",
            "stops": [],
        }

    monkeypatch.setattr(rescue_consumer, "replan_rescue", committed_rescue)
    fields = {"event_type": "route.rescue_requested", "event_id": "rescue-1"}

    with pytest.raises(ConnectionError):
        await rescue_consumer._handle_message(redis_client, "20-0", fields)
    assert not any(action[0] == "xack" for action in redis_client.actions)

    redis_client.fail_on_xadd_count = None
    await rescue_consumer._handle_message(redis_client, "20-0", fields)
    assert redis_client.actions[-1] == ("xack", "route_stream", "routing-rescue-workers", "20-0")
