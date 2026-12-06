# Hard definitions of order_stream, route_stream, driver_stream
# Strict Pydantic event envelope definitions per Redis Stream.

from datetime import datetime
from typing import Optional, List, Dict, Any, Literal
from pydantic import BaseModel, Field, field_validator

class OrderCreatedEvent(BaseModel):
    """Event envelope for a newly placed order before warehouse handoff."""
    event_id: str
    order_id: str
    merchant_id: str
    warehouse_id: Optional[str] = None
    dropoff_location: str
    dropoff_raw_address: str
    time_window: str
    weight_kg: float
    volume_m3: float
    created_at: str

class OrderSentEvent(BaseModel):
    """Merchant handoff event consumed by the routing pipeline."""
    event_id: str
    order_id: str
    merchant_id: str
    warehouse_id: str
    dropoff_location: str
    dropoff_raw_address: str
    time_window: str
    weight_kg: float
    volume_m3: float
    created_at: str
    event_type: str = "order.sent"

class RouteStopEvent(BaseModel):
    """Privacy-minimized stop needed to render an assigned route."""
    order_id: str
    sequence: int = Field(ge=1)
    lat: float = Field(ge=-90, le=90)
    lng: float = Field(ge=-180, le=180)
    eta: Optional[str] = None


class RoutePublishedEvent(BaseModel):
    """Versioned, privacy-minimized route snapshot published by Routing Worker."""
    event_id: str
    route_id: str
    event_type: Literal["route.published"] = "route.published"
    warehouse_id: Optional[str] = None
    version: int = Field(ge=1)
    status: Literal["planned", "in_progress"] = "planned"
    vehicle_id: str
    driver_id: str
    driver_name: str
    vehicle_registration: str
    stops: List[RouteStopEvent]
    created_at: str

    @field_validator("stops", mode="before")
    @classmethod
    def parse_stream_stops(cls, value):
        if isinstance(value, str):
            import json
            return json.loads(value)
        return value


class RouteRescueRequestedEvent(BaseModel):
    """Dispatcher request for Routing Worker to re-plan an active route."""
    event_type: Literal["route.rescue_requested"] = "route.rescue_requested"
    event_id: str
    route_id: str
    requested_by: str
    expected_version: int = Field(ge=1)
    shift_end: str
    requested_at: str


class RouteRescueFailedEvent(BaseModel):
    """Dispatcher-visible reason an active route could not be replanned."""
    event_id: str
    event_type: Literal["route.rescue_failed"] = "route.rescue_failed"
    request_event_id: str
    route_id: str
    expected_version: int = Field(ge=1)
    reason: str
    failed_at: str


class DispatchOptimizeRequestedEvent(BaseModel):
    """Dispatcher-selected warehouse batch and eligible vehicles for VROOM."""
    event_id: str
    event_type: Literal["dispatch.optimize_requested"] = "dispatch.optimize_requested"
    warehouse_id: str
    order_ids: List[str]
    vehicle_ids: List[str]
    requested_by: str
    requested_at: str
    shift_start: str
    shift_end: str

    @field_validator("order_ids", "vehicle_ids", mode="before")
    @classmethod
    def parse_id_lists(cls, value):
        if isinstance(value, str):
            import json
            return json.loads(value)
        return value


class DispatchOptimizeCompletedEvent(BaseModel):
    """Optimization outcome broadcast after route writes have committed."""
    event_id: str
    event_type: Literal["dispatch.optimize_completed"] = "dispatch.optimize_completed"
    request_event_id: str
    assigned_order_ids: List[str]
    unassigned_order_ids: List[str]
    route_ids: List[str]
    rejection_reason: Optional[str] = None
    completed_at: str

    @field_validator("assigned_order_ids", "unassigned_order_ids", "route_ids", mode="before")
    @classmethod
    def parse_result_lists(cls, value):
        if isinstance(value, str):
            import json
            return json.loads(value)
        return value

class DriverTelemetryEvent(BaseModel):
    """Event envelope for driver_events_stream (location updates, arrivals, completed, failed)."""
    event_id: str
    driver_id: str
    event_type: str  # e.g., 'driver.location.updated', 'stop.arrived', 'delivery.completed', 'delivery.failed'
    latitude: float
    longitude: float
    current_route_id: Optional[str] = None
    order_id: Optional[str] = None
    pod_photo_url: Optional[str] = None
    failure_reason: Optional[str] = None
    timestamp: str


class DriverRouteStartedEvent(BaseModel):
    """Event envelope for a driver starting an assigned route."""
    event_id: str
    route_id: str
    driver_id: str
    event_type: str = "route.started"
    timestamp: str
