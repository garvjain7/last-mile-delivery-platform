from decimal import Decimal
from types import SimpleNamespace

from services.routing_worker.app.consumers.dispatch_service import (
    _order_delivery_amount,
    _validate_solution_accounting,
    _vehicle_capacity,
    _vroom_delivery_job,
)
from services.routing_worker.app.consumers.rescue_service import (
    RescueRequestRejected,
    _rescue_vehicle_capacity,
    _split_arrived_stop,
)
import pytest


def test_order_dimensions_convert_to_grams_and_cubic_centimetres():
    order = SimpleNamespace(weight_kg=Decimal("1.234"), volume_m3=Decimal("0.001234"))

    assert _order_delivery_amount(order) == [1234, 1234]


def test_delivery_amount_rounds_up_to_avoid_understating_parcel_size():
    order = SimpleNamespace(weight_kg=Decimal("0.0001"), volume_m3=Decimal("0.0000001"))

    assert _order_delivery_amount(order) == [1, 1]


def test_vehicle_capacity_rounds_down_to_avoid_overstating_capacity():
    vehicle = SimpleNamespace(max_weight_kg=Decimal("1.2349"), max_volume_m3=Decimal("0.0012349"))

    assert _vehicle_capacity(vehicle) == [1234, 1234]


def test_vroom_jobs_include_the_configured_stop_service_time():
    order = SimpleNamespace(
        weight_kg=Decimal("1"), volume_m3=Decimal("0.001"),
        window_earliest=None, window_latest=None,
    )

    job = _vroom_delivery_job(order, 7)

    assert job["id"] == 7
    assert job["location_index"] == 7
    assert job["service"] > 0
    assert job["delivery"] == [1000, 1000]


def _rescue_job(order_id: str, sequence: int):
    return {
        "order": SimpleNamespace(id=order_id),
        "stop": SimpleNamespace(sequence=sequence),
    }


def test_rescue_pins_the_arrived_stop_and_only_returns_later_jobs_for_vroom():
    first = _rescue_job("order-1", 2)
    second = _rescue_job("order-2", 3)
    third = _rescue_job("order-3", 4)

    pinned, jobs = _split_arrived_stop([first, second, third], "order-1")

    assert pinned is first
    assert jobs == [second, third]


def test_rescue_rejects_arrived_stop_not_pending_on_route():
    with pytest.raises(RescueRequestRejected):
        _split_arrived_stop([_rescue_job("order-1", 2)], "other-order")


def test_rescue_rejects_arrived_stop_that_is_not_next():
    first = _rescue_job("order-1", 2)
    second = _rescue_job("order-2", 3)

    with pytest.raises(RescueRequestRejected):
        _split_arrived_stop([first, second], "order-2")


def test_rescue_capacity_reserves_the_arrived_parcel_until_it_is_delivered():
    vehicle = SimpleNamespace(max_weight_kg=Decimal("10"), max_volume_m3=Decimal("0.01"))
    order = SimpleNamespace(weight_kg=Decimal("2"), volume_m3=Decimal("0.002"))

    assert _rescue_vehicle_capacity(vehicle, order) == [8000, 8000]


def test_rescue_rejects_an_arrived_parcel_that_exceeds_vehicle_capacity():
    vehicle = SimpleNamespace(max_weight_kg=Decimal("1"), max_volume_m3=Decimal("0.01"))
    order = SimpleNamespace(weight_kg=Decimal("2"), volume_m3=Decimal("0.002"))

    with pytest.raises(RescueRequestRejected):
        _rescue_vehicle_capacity(vehicle, order)


def test_vroom_accounting_accepts_routes_and_unassigned_orders_once():
    solution = {
        "routes": [{"vehicle": 3, "steps": [{"type": "start"}, {"type": "job", "id": 1}]}],
        "unassigned": [{"id": 2, "type": "job"}],
    }

    _validate_solution_accounting(solution, {"order-a": 1, "order-b": 2}, {"vehicle-a": 3})


@pytest.mark.parametrize("solution", [
    {"routes": [], "unassigned": []},
    {"routes": [{"vehicle": 3, "steps": [{"type": "job", "id": 1}]}], "unassigned": [{"id": 1}]},
    {"routes": [{"vehicle": 99, "steps": [{"type": "job", "id": 1}]}], "unassigned": [{"id": 2}]},
    {"routes": [{"vehicle": 3, "steps": [{"type": "job", "id": 9}]}], "unassigned": [{"id": 2}]},
])
def test_vroom_accounting_rejects_incomplete_duplicate_or_unknown_assignments(solution):
    with pytest.raises(RuntimeError):
        _validate_solution_accounting(solution, {"order-a": 1, "order-b": 2}, {"vehicle-a": 3})
