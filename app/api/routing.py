import logging

from fastapi import APIRouter, HTTPException
from sqlalchemy import text

from app.core.database import AsyncSessionLocal
from app.schemas.routing import (
    BatchRoutingPreviewRequest,
    BatchRoutingPreviewResponse,
    GlobalRoutingPreviewRequest,
    GlobalRoutingPreviewResponse,
    RoutingOptimizationResponse,
    RoutingPreviewRequest,
    RoutingPreviewResponse,
    WarehouseTripRoutingPreviewRequest,
    WarehouseTripRoutingPreviewResponse,
)
from app.services.routing_preparation import (
    prepare_routing_inputs,
)
from app.services.batch_assignment import BatchDefinition
from app.services.batch_routing_optimization import (
    preview_batch_route_optimization,
)
from app.services.global_trip_optimization import (
    preview_global_trip_optimization,
)
from app.services.routing_optimization import preview_route_optimization
from app.services.warehouse_trip_optimization import (
    preview_warehouse_trip_optimization,
)

router = APIRouter(
    prefix="/api/v1/routing",
    tags=["Routing"],
)
logger = logging.getLogger(__name__)



@router.post(
    "/preview",
    response_model=RoutingPreviewResponse,
)
async def preview_routing(
    request: RoutingPreviewRequest,
):
    async with AsyncSessionLocal() as session:
        warehouse_result = await session.execute(
            text(
                """
                SELECT id
                FROM public.warehouses
                WHERE id = :warehouse_id
                """
            ),
            {"warehouse_id": request.warehouse_id},
        )

        if warehouse_result.fetchone() is None:
            raise HTTPException(
                status_code=404,
                detail="Warehouse not found.",
            )

        result = await session.execute(
            text(
                """
                SELECT
                    COUNT(*) AS total_pending,
                    COUNT(*) FILTER (
                        WHERE window_latest < NOW()
                    ) AS late_delivery_orders,
                    COUNT(*) FILTER (
                        WHERE window_earliest IS NULL
                           OR window_latest IS NULL
                    ) AS missing_time_window_orders
                FROM (
                    SELECT
                        window_earliest,
                        window_latest
                    FROM public.orders
                    WHERE warehouse_id = :warehouse_id
                      AND status::text = 'pending'
                    ORDER BY created_at ASC, id ASC
                    LIMIT :max_orders
                    OFFSET :offset
                ) AS pending_orders
                """
            ),
            {
                "warehouse_id": request.warehouse_id,
                "max_orders": request.max_orders,
                "offset": request.offset,
            },
        )

        counts = result.mappings().one()

    total = counts["total_pending"]
    late = counts["late_delivery_orders"]
    missing = counts["missing_time_window_orders"]

    return RoutingPreviewResponse(
        status="preview_ready",
        warehouse_id=request.warehouse_id,
        orders_considered=total,
        late_delivery_orders=late,
        missing_time_window_orders=missing,
        message=(
            f"Found {total} pending orders. "
            f"{late} have expired delivery windows and can be "
            "considered for late-delivery planning. "
            f"{missing} have incomplete time windows. "
            "No orders were modified."
        ),
    )



@router.post("/prepare")
async def prepare_routing(
    request: RoutingPreviewRequest,
):
    try:
        result = await prepare_routing_inputs(
            warehouse_id=request.warehouse_id,
            max_orders=request.max_orders,
            offset=request.offset,
        )
        return result

    except ValueError as exc:
        raise HTTPException(
            status_code=400,
            detail=str(exc),
        ) from exc


@router.post(
    "/optimize-preview",
    response_model=RoutingOptimizationResponse,
)
async def optimize_routing_preview(
    request: RoutingPreviewRequest,
):
    try:
        result = await preview_route_optimization(
            warehouse_id=request.warehouse_id,
            max_orders=request.max_orders,
            offset=request.offset,
        )
        return result

    except ValueError as exc:
        raise HTTPException(
            status_code=400,
            detail=str(exc),
        ) from exc

    except RuntimeError as exc:
        logger.exception(
            "Routing optimize-preview failed (max_orders=%s)",
            request.max_orders,
        )
        raise HTTPException(
            status_code=502,
            detail=str(exc),
        ) from exc


@router.post(
    "/optimize-preview/batches",
    response_model=BatchRoutingPreviewResponse,
)
async def optimize_routing_batches_preview(
    request: BatchRoutingPreviewRequest,
):
    try:
        batches = [
            BatchDefinition(
                batch_number=batch.batch_number,
                offset=batch.offset,
                max_orders=batch.max_orders,
            )
            for batch in request.batches
        ]
        return await preview_batch_route_optimization(
            warehouse_id=request.warehouse_id,
            batches=batches,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=400,
            detail=str(exc),
        ) from exc
    except RuntimeError as exc:
        logger.exception("Batch routing optimize-preview failed.")
        raise HTTPException(
            status_code=502,
            detail=str(exc),
        ) from exc


@router.post(
    "/warehouse/optimize-preview",
    response_model=WarehouseTripRoutingPreviewResponse,
)
async def optimize_warehouse_trip_preview(
    request: WarehouseTripRoutingPreviewRequest,
):
    try:
        return await preview_warehouse_trip_optimization(request.warehouse_id)
    except ValueError as exc:
        raise HTTPException(
            status_code=400,
            detail=str(exc),
        ) from exc
    except RuntimeError as exc:
        logger.exception("Warehouse trip optimize-preview failed.")
        raise HTTPException(
            status_code=502,
            detail=str(exc),
        ) from exc


@router.post(
    "/global/optimize-preview",
    response_model=GlobalRoutingPreviewResponse,
)
async def optimize_global_routing_preview(
    _request: GlobalRoutingPreviewRequest,
):
    try:
        return await preview_global_trip_optimization()
    except ValueError as exc:
        raise HTTPException(
            status_code=400,
            detail=str(exc),
        ) from exc
    except RuntimeError as exc:
        logger.exception("Global routing optimize-preview failed.")
        raise HTTPException(
            status_code=502,
            detail=str(exc),
        ) from exc
