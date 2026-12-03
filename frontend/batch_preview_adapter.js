(function attachBatchPreviewAdapter(root) {
  "use strict";

  function createRequest(warehouseId, batches) {
    return {
      warehouse_id: warehouseId,
      batches: batches.map((batch) => ({
        batch_number: batch.batch,
        offset: batch.offset,
        max_orders: batch.maxOrders,
      })),
    };
  }

  function metric(metrics, group, field, legacyResult, legacyField) {
    const source = metrics && metrics[group];
    if (source && Object.prototype.hasOwnProperty.call(source, field)) {
      return source[field];
    }
    return legacyResult && Object.prototype.hasOwnProperty.call(legacyResult, legacyField)
      ? legacyResult[legacyField] : null;
  }

  function enrichVroomRoutes(routes, prepared) {
    const jobs = Array.isArray(prepared && prepared.jobs) ? prepared.jobs : [];
    const jobsById = new Map(jobs.map((job) => [String(job.order_id), job]));
    const warehouse = prepared && prepared.warehouse_location;

    return (Array.isArray(routes) ? routes : []).map((route) => ({
      ...route,
      stops: (Array.isArray(route.stops) ? route.stops : []).map((stop) => {
        if (stop.type === "warehouse" && warehouse) {
          return {
            ...stop,
            latitude: warehouse.latitude,
            longitude: warehouse.longitude,
          };
        }
        if (stop.type !== "order") return { ...stop };

        const job = jobsById.get(String(stop.order_id));
        const location = job && job.location;
        if (!Array.isArray(location) || location.length < 2) return { ...stop };
        return {
          ...stop,
          latitude: location[1],
          longitude: location[0],
        };
      }),
    }));
  }

  function preparedOrderIds(prepared) {
    const jobs = Array.isArray(prepared && prepared.jobs) ? prepared.jobs : [];
    const rejected = Array.isArray(prepared && prepared.orders_rejected)
      ? prepared.orders_rejected : [];
    return [
      ...jobs.map((job) => job && job.order_id),
      ...rejected.map((order) => order && order.order_id),
    ].filter((orderId) => orderId !== null && orderId !== undefined
      && String(orderId).trim() !== "").map(String);
  }

  function validateBatchResults(results, plan) {
    const validated = results.map((batch, index) => {
      const expected = plan[index];
      const issues = [];
      const prepared = batch.prepared;
      const orderIds = preparedOrderIds(prepared);
      const consideredValue = prepared && prepared.orders_considered;
      const considered = Number.isInteger(consideredValue) ? consideredValue : null;

      if (!expected) {
        issues.push("This batch was not present in the requested batch plan.");
      } else {
        if (batch.batch !== expected.batch || batch.offset !== expected.offset
          || batch.orderCount !== expected.maxOrders) {
          issues.push("Batch details do not match the requested batch plan.");
        }
        if (!prepared || considered !== expected.maxOrders) {
          const consideredLabel = considered === null
            ? "an unavailable number" : considered;
          issues.push(
            `Backend preparation reports ${consideredLabel} of ${expected.maxOrders} requested orders considered.`,
          );
        }
        if (orderIds.length !== expected.maxOrders) {
          issues.push(
            `Backend returned IDs for ${orderIds.length} of ${expected.maxOrders} requested orders.`,
          );
        }
      }

      if (!prepared) {
        issues.push("Backend preparation details are missing.");
      }
      if (new Set(orderIds).size !== orderIds.length) {
        issues.push("Duplicate order IDs were reported within this batch.");
      }

      return { batch, issues, orderIds };
    });

    const orderIdBatchIndexes = new Map();
    validated.forEach(({ orderIds }, index) => {
      orderIds.forEach((orderId) => {
        const indexes = orderIdBatchIndexes.get(orderId) || [];
        indexes.push(index);
        orderIdBatchIndexes.set(orderId, indexes);
      });
    });
    orderIdBatchIndexes.forEach((indexes) => {
      if (indexes.length < 2) return;
      new Set(indexes).forEach((index) => {
        validated[index].issues.push("Order IDs overlap with another batch.");
      });
    });

    return validated.map(({ batch, issues }) => ({
      ...batch,
      integrityStatus: issues.length ? "incomplete" : "complete",
      integrityMessage: [...new Set(issues)].join(" "),
    }));
  }

  function normalizeResponse(response) {
    if (!response || !Array.isArray(response.results)) {
      throw new Error("The batch optimization API returned no batch results.");
    }
    if (response.batch_count !== response.results.length) {
      throw new Error("The batch optimization API returned an inconsistent batch count.");
    }

    return response.results.map((batch) => {
      const prepared = batch.prepared && typeof batch.prepared === "object"
        ? batch.prepared : null;
      const optimization = batch.optimization_result
        && typeof batch.optimization_result === "object"
        ? batch.optimization_result : {};
      const metrics = batch.comparison_metrics || {};
      const ortools = batch.ortools_gls_results || {};
      const hybrid = ortools.hybrid || {};
      const original = ortools.original_distance_only || {};
      const vroom = batch.vroom_results || {};
      const isAssigned = batch.assignment_status === "assigned";
      const hasSuccessfulOptimizer = [
        original.status,
        hybrid.status,
        vroom.status,
      ].some((status) => status === "completed");
      const status = !isAssigned
        ? "unassignable"
        : hasSuccessfulOptimizer
          ? "optimization_preview_ready"
          : "optimization_preview_failed";

      const enrichedVroomRoutes = enrichVroomRoutes(
        vroom.routes,
        prepared,
      );
      const hybridRoutes = hybrid.status === "completed"
        && Array.isArray(hybrid.routes) ? hybrid.routes : [];
      const displayRoutes = hybridRoutes.length
        ? hybridRoutes
        : vroom.status === "completed" ? enrichedVroomRoutes : [];
      const selectedVehicle = isAssigned ? {
        vehicle_id: batch.selected_vehicle_id,
        driver_id: batch.selected_driver_id,
        capacity_weight_grams: batch.vehicle_weight_capacity_grams,
        capacity_volume_cm3: batch.vehicle_volume_capacity_cm3,
      } : null;
      const initialDistance = metric(
        metrics, "initial", "distance_metres", optimization, "initial_distance_metres",
      );
      const hybridDistance = metric(
        metrics, "ortools_hybrid", "distance_metres", optimization, "hybrid_distance_metres",
      );
      const hybridImprovement = metric(
        metrics, "ortools_hybrid", "improvement_percent", optimization, "hybrid_improvement_percent",
      );

      const result = {
        ...optimization,
        status,
        assignment_status: batch.assignment_status,
        optimization_status: batch.optimization_status,
        selected_vehicle_id: batch.selected_vehicle_id,
        selected_driver_id: batch.selected_driver_id,
        selected_vehicle: selectedVehicle,
        ortools_gls_results: batch.ortools_gls_results,
        vroom_results: batch.vroom_results,
        comparison_metrics: metrics,
        batch_total_weight_grams: batch.batch_total_weight_grams,
        batch_total_volume_cm3: batch.batch_total_volume_cm3,
        vehicle_weight_capacity_grams: batch.vehicle_weight_capacity_grams,
        vehicle_volume_capacity_cm3: batch.vehicle_volume_capacity_cm3,
        weight_utilization_percent: batch.weight_utilization_percent,
        volume_utilization_percent: batch.volume_utilization_percent,
        orders_considered: prepared && prepared.orders_considered !== undefined
          ? prepared.orders_considered
          : batch.prepared_order_count + batch.rejected_order_count,
        jobs_prepared: batch.prepared_order_count,
        rejected_order_count: batch.rejected_order_count,
        orders_rejected: prepared ? prepared.orders_rejected : null,
        vehicles_prepared: prepared ? prepared.vehicles_prepared : null,
        warehouse_id: prepared && prepared.warehouse_id
          ? prepared.warehouse_id : response.warehouse_id,
        warehouse_location: prepared ? prepared.warehouse_location : null,
        initial_distance_metres: initialDistance,
        initial_duration_seconds: metric(
          metrics, "initial", "duration_seconds", optimization, "initial_duration_seconds",
        ),
        optimized_distance_metres: metric(
          metrics, "two_opt", "distance_metres", optimization, "optimized_distance_metres",
        ),
        optimized_duration_seconds: metric(
          metrics, "two_opt", "duration_seconds", optimization, "optimized_duration_seconds",
        ),
        distance_saved_metres: metric(
          metrics, "two_opt", "distance_saved_metres", optimization, "distance_saved_metres",
        ),
        improvement_percent: metric(
          metrics, "two_opt", "improvement_percent", optimization, "improvement_percent",
        ),
        two_opt_runtime_seconds: metric(
          metrics, "two_opt", "runtime_seconds", optimization, "two_opt_runtime_seconds",
        ),
        ortools_distance_only_metres: metric(
          metrics, "ortools_distance_only", "distance_metres",
          optimization, "ortools_distance_only_metres",
        ),
        ortools_distance_only_duration_seconds: metric(
          metrics, "ortools_distance_only", "duration_seconds",
          optimization, "ortools_distance_only_duration_seconds",
        ),
        ortools_distance_only_improvement_percent: metric(
          metrics, "ortools_distance_only", "improvement_percent",
          optimization, "ortools_distance_only_improvement_percent",
        ),
        ortools_distance_only_runtime_seconds: metric(
          metrics, "ortools_distance_only", "runtime_seconds",
          optimization, "ortools_distance_only_runtime_seconds",
        ),
        hybrid_distance_metres: hybridDistance,
        hybrid_duration_seconds: metric(
          metrics, "ortools_hybrid", "duration_seconds",
          optimization, "hybrid_duration_seconds",
        ),
        hybrid_improvement_percent: hybridImprovement,
        hybrid_runtime_seconds: metric(
          metrics, "ortools_hybrid", "runtime_seconds",
          optimization, "hybrid_runtime_seconds",
        ),
        vroom_distance_metres: metric(
          metrics, "vroom", "distance_metres", optimization, "vroom_distance_metres",
        ),
        vroom_duration_seconds: metric(
          metrics, "vroom", "duration_seconds", optimization, "vroom_duration_seconds",
        ),
        vroom_runtime_seconds: metric(
          metrics, "vroom", "runtime_seconds", optimization, "vroom_runtime_seconds",
        ),
        ortools_distance_metres: hybridDistance,
        ortools_duration_seconds: metric(
          metrics, "ortools_hybrid", "duration_seconds",
          optimization, "hybrid_duration_seconds",
        ),
        ortools_runtime_seconds: metric(
          metrics, "ortools_hybrid", "runtime_seconds",
          optimization, "hybrid_runtime_seconds",
        ),
        ortools_improvement_percent: hybridImprovement,
        ortools_routes: displayRoutes,
        vroom_routes: enrichedVroomRoutes,
        route_source: hybridRoutes.length ? "ortools_hybrid"
          : displayRoutes.length ? "vroom" : null,
        errors: Array.isArray(batch.errors) ? batch.errors : [],
        message: batch.reason || (Array.isArray(batch.errors)
          ? batch.errors.map((error) => error.message).filter(Boolean).join(" ")
          : ""),
      };

      return {
        batch: batch.batch_number,
        batchIndex: batch.batch_index,
        maxOrders: batch.requested_order_count,
        offset: batch.offset,
        orderCount: batch.requested_order_count,
        assignmentStatus: batch.assignment_status,
        optimizationStatus: batch.optimization_status,
        reason: batch.reason,
        errors: result.errors,
        result,
        prepared,
      };
    });
  }

  const adapter = {
    createRequest,
    normalizeResponse,
    validateBatchResults,
  };
  if (typeof module !== "undefined" && module.exports) {
    module.exports = adapter;
  } else {
    root.BatchPreviewAdapter = adapter;
  }
}(typeof window !== "undefined" ? window : globalThis));
