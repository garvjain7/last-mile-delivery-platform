from datetime import datetime, time
from uuid import UUID

from pydantic import BaseModel


class WarehouseInfo(BaseModel):
    id: UUID
    code: str
    name: str
    address: str
    latitude: float | None
    longitude: float | None
    is_active: bool


class DashboardSummary(BaseModel):
    warehouses: list[WarehouseInfo]
    total_warehouses: int
    total_pending_orders: int
    pending_orders_with_valid_coordinates: int
    total_active_vehicles: int
    total_drivers: int
    available_drivers: int


class PendingOrderInfo(BaseModel):
    id: UUID
    recipient_name: str
    delivery_address: str
    latitude: float | None
    longitude: float | None
    weight_kg: float
    volume_m3: float
    window_earliest: datetime | None
    window_latest: datetime | None


class EligibleDriverInfo(BaseModel):
    driver_id: UUID
    status: str
    shift_start: time | None
    shift_end: time | None
    vehicle_id: UUID
    vehicle_type: str
    registration_number: str
    capacity_weight_kg: float
    capacity_volume_m3: float


class EligibleVehicleInfo(BaseModel):
    vehicle_id: UUID
    vehicle_type: str
    registration_number: str
    is_active: bool
    capacity_weight_kg: float
    capacity_volume_m3: float
    drivers: list[EligibleDriverInfo]


class WarehouseInventory(BaseModel):
    warehouse: WarehouseInfo
    pending_orders: list[PendingOrderInfo]
    eligible_drivers: list[EligibleDriverInfo]
    eligible_vehicles: list[EligibleVehicleInfo]
    total_pending_orders: int
    prepared_orders: int
    eligible_vehicle_count: int
    order_limit: int
    order_offset: int
