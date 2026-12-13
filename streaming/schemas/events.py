# Hard definitions of order_stream, route_stream, driver_stream
# Strict Pydantic event envelope definitions per Redis Stream.

import json
from datetime import datetime
from typing import Optional, List, Dict, Any, Literal
from uuid import UUID
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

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
    model_config = ConfigDict(extra="forbid")

    event_type: Literal["driver.location.updated", "stop.arrived", "delivery.completed", "delivery.failed"]
    latitude: float = Field(ge=-90, le=90)
    longitude: float = Field(ge=-180, le=180)
    current_route_id: Optional[str] = None
    order_id: Optional[str] = None
    pod_photo_url: Optional[str] = None
    failure_reason: Optional[str] = None
    failure_notes: Optional[str] = Field(default=None, max_length=500)
    return_to_hub: bool = False
    timestamp: str

    @model_validator(mode="after")
    def validate_context(self):
        if self.event_type != "driver.location.updated" and self.current_route_id is None:
            raise ValueError("current_route_id is required for route events.")
        if self.event_type in {"stop.arrived", "delivery.completed", "delivery.failed"} and self.order_id is None:
            raise ValueError("order_id is required for stop events.")
        if self.event_type == "delivery.failed" and self.failure_reason not in {"recipient_unavailable", "wrong_address", "refused", "other"}:
            raise ValueError("A valid failure_reason is required for failed deliveries.")
        if self.event_type != "delivery.failed" and (self.failure_reason is not None or self.failure_notes or self.return_to_hub):
            raise ValueError("Failure details are only valid for failed deliveries.")
        return self


class DriverRouteStartedEvent(BaseModel):
    """Event envelope for a driver starting an assigned route."""
    model_config = ConfigDict(extra="forbid")

    event_id: UUID
    route_id: UUID
    driver_id: UUID
    event_type: Literal["route.started"] = "route.started"
    timestamp: str


class DriverPickupConfirmedEvent(BaseModel):
    model_config = ConfigDict(extra="forbid")

    event_id: UUID
    driver_id: UUID
    event_type: Literal["pickup.confirmed"] = "pickup.confirmed"
    route_id: UUID
    scanned_order_ids: List[UUID] = Field(min_length=1)
    timestamp: str

    @field_validator("scanned_order_ids", mode="before")
    @classmethod
    def decode_order_ids(cls, value):
        if isinstance(value, str):
            try:
                return json.loads(value)
            except json.JSONDecodeError as exc:
                raise ValueError("scanned_order_ids must be valid JSON in the stream.") from exc
        return value


class DriverOtpVerifiedEvent(BaseModel):
    model_config = ConfigDict(extra="forbid")

    event_id: UUID
    driver_id: UUID
    event_type: Literal["delivery.otp_verified"] = "delivery.otp_verified"
    route_id: UUID
    order_id: UUID
    timestamp: str


class DriverEvidenceCapturedEvent(BaseModel):
    model_config = ConfigDict(extra="forbid")

    event_id: UUID
    driver_id: UUID
    event_type: Literal["pod.captured"] = "pod.captured"
    route_id: UUID
    order_id: UUID
    object_key: str = Field(min_length=1, max_length=500)
    evidence_type: Literal["photo"] = "photo"
    timestamp: str
