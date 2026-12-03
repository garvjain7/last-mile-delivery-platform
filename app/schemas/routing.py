from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class RoutingPreviewRequest(BaseModel):
    warehouse_id: UUID
    max_orders: int = Field(default=100, ge=1, le=200)
    offset: int = Field(default=0, ge=0)


class RoutingBatchDefinitionRequest(BaseModel):
    batch_number: int = Field(ge=1)
    offset: int = Field(ge=0)
    max_orders: int = Field(ge=1, le=30)


class BatchRoutingPreviewRequest(BaseModel):
    warehouse_id: UUID
    batches: list[RoutingBatchDefinitionRequest]


class GlobalRoutingPreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")


class WarehouseTripRoutingPreviewRequest(BaseModel):
    warehouse_id: UUID


class BatchRoutingPreviewResult(BaseModel):
    batch_number: int
    batch_index: int
    offset: int
    requested_order_count: int
    prepared_order_count: int
    rejected_order_count: int
    status: str
    assignment_status: str
    selected_vehicle_id: str | None = None
    selected_driver_id: str | None = None
    batch_total_weight_grams: int | None = None
    batch_total_volume_cm3: int | None = None
    vehicle_weight_capacity_grams: int | None = None
    vehicle_volume_capacity_cm3: int | None = None
    weight_utilization_percent: float | None = None
    volume_utilization_percent: float | None = None
    reason: str | None = None
    optimization_status: str
    ortools_gls_results: dict | None = None
    vroom_results: dict | None = None
    comparison_metrics: dict | None = None
    errors: list[dict]
    prepared: dict | None = None
    optimization_result: dict | None = None


class BatchRoutingPreviewResponse(BaseModel):
    status: str
    warehouse_id: UUID
    batch_count: int
    results: list[BatchRoutingPreviewResult]


class RoutingPreviewResponse(BaseModel):
    status: str
    warehouse_id: UUID
    orders_considered: int
    late_delivery_orders: int
    missing_time_window_orders: int
    message: str


class OptimizedStop(BaseModel):
    type: str
    order_id: UUID | None = None


class WarehouseLocation(BaseModel):
    latitude: float = Field(ge=-90, le=90, allow_inf_nan=False)
    longitude: float = Field(ge=-180, le=180, allow_inf_nan=False)


class RouteStop(BaseModel):
    type: str
    order_id: UUID | None = None
    latitude: float = Field(ge=-90, le=90, allow_inf_nan=False)
    longitude: float = Field(ge=-180, le=180, allow_inf_nan=False)


class VehicleOptimizedRoute(BaseModel):
    vehicle_id: str
    driver_id: str
    stops: list[OptimizedStop]
    distance_metres: float
    duration_seconds: float


class VehicleRouteResult(BaseModel):
    vehicle_id: UUID
    driver_id: UUID
    stops: list[RouteStop]
    distance_metres: float
    duration_seconds: float

    assigned_weight_grams: int
    assigned_volume_cm3: int

    weight_capacity_grams: int
    volume_capacity_cm3: int

    weight_utilization_percent: float
    volume_utilization_percent: float


class VroomRouteResult(BaseModel):
    vehicle_id: str
    driver_id: str
    stops: list[OptimizedStop]
    distance_metres: float
    duration_seconds: float
    assigned_weight_grams: int
    assigned_volume_cm3: int
    weight_capacity_grams: int
    volume_capacity_cm3: int
    weight_utilization_percent: float
    volume_utilization_percent: float


class RoutingOptimizationResponse(BaseModel):
    status: str
    warehouse_id: UUID
    warehouse_location: WarehouseLocation | None = None

    orders_considered: int = 0
    jobs_prepared: int = 0
    orders_rejected: list[dict] = Field(default_factory=list)
    vehicles_prepared: int = 0
    ortools_routes: list[VehicleRouteResult] = Field(
        default_factory=list
    )
    vroom_routes: list[VroomRouteResult] = Field(
        default_factory=list
    )
    vroom_unassigned_orders: list[dict] = Field(default_factory=list)

    vroom_distance_metres: float = 0
    vroom_duration_seconds: float = 0
    vroom_runtime_seconds: float = 0

    # Original route
    initial_route: list[OptimizedStop] = Field(default_factory=list)
    initial_distance_metres: float = 0
    initial_duration_seconds: float = 0

    # Existing 2-opt result
    optimized_route: list[OptimizedStop] = Field(default_factory=list)
    optimized_distance_metres: float = 0
    optimized_duration_seconds: float = 0
    distance_saved_metres: float = 0
    improvement_percent: float = 0
    two_opt_runtime_seconds: float = 0

    # New OR-Tools + Guided Local Search result
    ortools_route: list[OptimizedStop] = Field(default_factory=list)
    ortools_distance_metres: float = 0
    ortools_duration_seconds: float = 0
    ortools_distance_saved_metres: float = 0
    ortools_improvement_percent: float = 0
    ortools_runtime_seconds: float = 0

    # Original OR-Tools + GLS (distance only)
    ortools_distance_only_metres: float = 0
    ortools_distance_only_duration_seconds: float = 0
    ortools_distance_only_improvement_percent: float = 0
    ortools_distance_only_runtime_seconds: float = 0

    # Hybrid OR-Tools + GLS (distance and duration)
    hybrid_distance_metres: float = 0
    hybrid_duration_seconds: float = 0
    hybrid_improvement_percent: float = 0
    hybrid_runtime_seconds: float = 0

    message: str


class GlobalTripOptimizationResult(BaseModel):
    trip_id: str
    trip_sequence: int
    vehicle_id: str
    driver_id: str
    home_warehouse_id: str
    home_warehouse_location: WarehouseLocation
    start: dict
    end: dict
    order_ids: list[str]
    order_warehouse_ids: list[str]
    total_weight_grams: int
    total_volume_cm3: int
    capacity_weight_grams: int
    capacity_volume_cm3: int
    weight_utilization_percent: float
    volume_utilization_percent: float
    optimization_status: str
    optimizer_status: dict[str, str]
    optimization_result: dict | None = None
    errors: list[dict] = Field(default_factory=list)


class GlobalRoutingPreviewResponse(BaseModel):
    status: str
    planning_status: str
    warehouses: list[dict]
    trips: list[GlobalTripOptimizationResult]
    unassigned_orders: list[dict]
    rejected_orders: list[dict]
    inactive_warehouse_orders: list[dict]
    optimization_failures: list[dict]
    order_coverage: dict
    counts: dict[str, int]


class WarehouseTripRoutingPreviewResponse(GlobalRoutingPreviewResponse):
    warehouse_id: UUID