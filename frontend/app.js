(() => {
  "use strict";

  const API_BASE_URL = String(window.ROUTING_API_BASE_URL || window.location.origin).replace(/\/+$/, "");
  const WAREHOUSE_OPTIMIZE_PATH = "/api/v1/routing/warehouse/optimize-preview";
  const GLOBAL_OPTIMIZE_PATH = "/api/v1/routing/global/optimize-preview";
  const DASHBOARD_SUMMARY_PATH = "/api/v1/dashboard/summary";
  const INVENTORY_PATH = "/api/v1/dashboard/warehouses";
  const ORDER_PAGE_SIZE = 50;
  const ROUTE_COLORS = ["#3978e8", "#e58b39", "#1a9c78", "#925fd0", "#d34f69", "#239ba8"];

  const $ = (id) => document.getElementById(id);
  const el = {
    form: $("optimization-form"), warehouse: $("warehouse-id"),
    dashboardError: $("dashboard-error"), warehouseDirectory: $("warehouse-directory"),
    summaryWarehouses: $("summary-warehouses"), summaryPending: $("summary-pending"),
    summaryCoordinates: $("summary-coordinates"), summaryVehicles: $("summary-vehicles"),
    summaryDrivers: $("summary-drivers"), summaryAvailableDrivers: $("summary-available-drivers"),
    inventoryTitle: $("inventory-title"), inventorySubtitle: $("inventory-subtitle"),
    inventoryStatus: $("inventory-status"), inventoryError: $("inventory-error"),
    ordersPagination: $("orders-pagination"), loadMoreOrders: $("load-more-orders"),
    button: $("run-button"),
    warehousePlanSummary: $("warehouse-plan-summary"),
    warehousePlanPending: $("warehouse-plan-pending"),
    warehousePlanPrepared: $("warehouse-plan-prepared"),
    warehousePlanAssigned: $("warehouse-plan-assigned"),
    warehousePlanRejected: $("warehouse-plan-rejected"),
    warehousePlanUnassigned: $("warehouse-plan-unassigned"),
    warehousePlanFailed: $("warehouse-plan-failed"),
    warehousePlanPartial: $("warehouse-plan-partial"),
    warehousePlanNote: $("warehouse-plan-note"),
    warehousePlanRejectedList: $("warehouse-plan-rejected-list"),
    warehousePlanUnassignedList: $("warehouse-plan-unassigned-list"),
    warehousePlanFailuresList: $("warehouse-plan-failures-list"),
    globalButton: $("run-global-preview"), globalResults: $("global-results"),
    globalStatus: $("global-preview-status"), globalMessage: $("global-preview-message"),
    globalCoverageNote: document.querySelector(".global-coverage-note"),
    globalError: $("global-preview-error"),
    globalActivePending: $("global-active-pending"), globalPrepared: $("global-prepared"),
    globalRejected: $("global-rejected"), globalUnassigned: $("global-unassigned"),
    globalInactive: $("global-inactive"),
    globalOptimizationFailed: $("global-optimization-failed"),
    globalPartialOrders: $("global-partial-orders"),
    globalUnassignedList: $("global-unassigned-list"),
    globalRejectedList: $("global-rejected-list"),
    globalInactiveList: $("global-inactive-list"),
    globalVehicles: $("global-vehicles"),
    globalMapElement: $("global-route-map"),
    globalMapPlaceholder: $("global-map-placeholder"),
    globalMapMessage: $("global-map-message"),
    globalVehicleLegend: $("global-vehicle-legend"),
    error: $("inline-error"), status: $("status-banner"),
    statusTitle: $("status-title"), statusMessage: $("status-message"), statusBadge: $("status-badge"),
    ordersKpi: $("kpi-orders"), preparedKpi: $("kpi-prepared"), rejectedKpi: $("kpi-rejected"),
    availableKpi: $("kpi-available"), assignedKpi: $("kpi-assigned"),
    distanceKpi: $("kpi-distance"), durationKpi: $("kpi-duration"), runtimeKpi: $("kpi-runtime"),
    improvementKpi: $("kpi-improvement"), chart: $("comparison-chart"), comparison: $("comparison-body"),
    assignments: $("assignment-body"), assignmentCount: $("assignment-count"), sequence: $("sequence-body"),
    orders: $("orders-body"), drivers: $("drivers-body"), vehicles: $("vehicles-body"),
    orderCount: $("order-count"), driverCount: $("driver-count"), vehicleCount: $("vehicle-count"),
    ordersTable: $("orders-table"), driversTable: $("drivers-table"), vehiclesTable: $("vehicles-table"),
    mapElement: $("route-map"),
    mapPlaceholder: $("map-placeholder"), vehicleLegend: $("vehicle-legend"),
    sidebar: $("sidebar"), mobileMenu: $("mobile-menu"),
  };
  let map = null;
  let mapLayers = [];
  let globalMap = null;
  let globalMapLayers = [];
  let inventoryData = null;
  let inventoryRequest = 0;
  let previewRequestVersion = 0;
  let activePreviewRequest = null;
  let globalPreviewVersion = 0;
  let activeGlobalPreviewRequest = null;
  const NOT_CALCULATED = "Not calculated yet";

  function isNumeric(value) {
    return value !== null && value !== undefined && value !== ""
      && Number.isFinite(Number(value));
  }

  function setKpi(element, value) {
    element.textContent = value;
    element.classList.toggle("is-empty", value === NOT_CALCULATED);
  }

  function escapeHtml(value) {
    return String(value ?? "").replace(/[&<>"']/g, (c) => ({
      "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
    })[c]);
  }

  function number(value, digits = 0) {
    const n = Number(value);
    return isNumeric(value) ? new Intl.NumberFormat(undefined, { maximumFractionDigits: digits }).format(n) : "N/A";
  }

  function distance(metres) {
    return isNumeric(metres) ? `${number(Number(metres) / 1000, 2)} km` : "N/A";
  }

  function duration(seconds) {
    if (!isNumeric(seconds)) return "N/A";
    const n = Number(seconds);
    const minutes = Math.round(n / 60);
    return minutes < 60 ? `${number(minutes)} min` : `${Math.floor(minutes / 60)} hr${minutes % 60 ? ` ${minutes % 60} min` : ""}`;
  }

  function runtime(seconds) {
    return isNumeric(seconds) ? `${number(seconds, 3)} s` : "N/A";
  }

  function load(value, divisor, unit) {
    return isNumeric(value) ? `${number(Number(value) / divisor, 2)} ${unit}` : "N/A";
  }

  function status(state, title, message) {
    el.status.dataset.state = state;
    el.statusTitle.textContent = title;
    el.statusMessage.textContent = message;
    el.statusBadge.textContent = state.toUpperCase();
  }

  function showError(message) {
    el.error.textContent = message;
    el.error.hidden = false;
  }

  function clearError() {
    el.error.textContent = "";
    el.error.hidden = true;
  }

  function resetResultDisplay() {
    el.warehousePlanSummary.hidden = true;
    [
      el.ordersKpi, el.preparedKpi, el.rejectedKpi, el.availableKpi,
      el.assignedKpi, el.distanceKpi, el.durationKpi, el.runtimeKpi,
      el.improvementKpi,
    ].forEach((element) => { setKpi(element, NOT_CALCULATED); });
    el.assignmentCount.textContent = NOT_CALCULATED;
    el.chart.innerHTML = `<div class="chart-empty">${NOT_CALCULATED}</div>`;
    el.comparison.innerHTML = `<tr><td class="empty-cell" colspan="5">${NOT_CALCULATED}</td></tr>`;
    el.assignments.innerHTML = `<tr><td class="empty-cell" colspan="12">${NOT_CALCULATED}</td></tr>`;
    el.sequence.innerHTML = `<tr><td class="empty-cell" colspan="6">${NOT_CALCULATED}</td></tr>`;
    clearMap();
    el.vehicleLegend.innerHTML = "";
    el.mapPlaceholder.hidden = false;
    el.mapPlaceholder.querySelector("strong").textContent = NOT_CALCULATED;
    el.mapPlaceholder.querySelector("span:last-child").textContent = "Run a preview to load real warehouse and delivery coordinates.";
  }

  function setPreviewLoading(loading) {
    el.button.disabled = loading;
    el.button.classList.toggle("is-loading", loading);
    el.button.querySelector(".button-label").textContent =
      loading ? "Planning complete plan…" : "Run complete plan";
  }

  function invalidatePreviewRequests() {
    previewRequestVersion += 1;
    if (activePreviewRequest) activePreviewRequest.controller.abort();
    activePreviewRequest = null;
    setPreviewLoading(false);
  }

  function beginPreviewRequest() {
    invalidatePreviewRequests();
    const request = {
      version: previewRequestVersion,
      warehouseId: String(el.warehouse.value),
      controller: new AbortController(),
    };
    activePreviewRequest = request;
    setPreviewLoading(true);
    return request;
  }

  function isCurrentPreviewRequest(request) {
    return activePreviewRequest === request
      && request.version === previewRequestVersion
      && request.warehouseId === String(el.warehouse.value);
  }

  function finishPreviewRequest(request) {
    if (!isCurrentPreviewRequest(request)) return;
    activePreviewRequest = null;
    setPreviewLoading(false);
  }

  function setGlobalPreviewLoading(loading) {
    el.globalButton.disabled = loading;
    el.globalButton.classList.toggle("is-loading", loading);
    el.globalButton.querySelector(".button-label").textContent = loading
      ? "Planning global routes…"
      : "Global Routing Preview";
  }

  function beginGlobalPreviewRequest() {
    if (activeGlobalPreviewRequest) {
      activeGlobalPreviewRequest.controller.abort();
    }
    globalPreviewVersion += 1;
    const request = {
      version: globalPreviewVersion,
      controller: new AbortController(),
    };
    activeGlobalPreviewRequest = request;
    setGlobalPreviewLoading(true);
    return request;
  }

  function isCurrentGlobalPreviewRequest(request) {
    return activeGlobalPreviewRequest === request
      && request.version === globalPreviewVersion;
  }

  function finishGlobalPreviewRequest(request) {
    if (!isCurrentGlobalPreviewRequest(request)) return;
    activeGlobalPreviewRequest = null;
    setGlobalPreviewLoading(false);
  }

  function renderInputSummary(result) {
    if (result.status === "warehouse_not_found_or_inactive") {
      [el.ordersKpi, el.preparedKpi, el.rejectedKpi, el.availableKpi]
        .forEach((element) => setKpi(element, "N/A"));
      return;
    }
    setKpi(el.ordersKpi, number(result.orders_considered));
    setKpi(el.preparedKpi, number(result.jobs_prepared));
    setKpi(el.rejectedKpi, Array.isArray(result.orders_rejected)
      ? number(result.orders_rejected.length) : "N/A");
    setKpi(el.availableKpi, number(result.vehicles_prepared));
  }

  async function postJson(path, payload, signal) {
    let response;
    try {
      response = await fetch(`${API_BASE_URL}${path}`, {
        method: "POST",
        headers: { "Content-Type": "application/json", Accept: "application/json" },
        body: JSON.stringify(payload),
        signal,
      });
    } catch (error) {
      throw new Error(`Could not reach FastAPI at ${API_BASE_URL}. Check that the server is running and the API base URL is correct.`);
    }

    let data;
    try {
      const body = await response.text();
      data = body ? JSON.parse(body) : {};
    } catch (error) {
      throw new Error(`The API returned an unreadable response (HTTP ${response.status}).`);
    }
    if (!response.ok) {
      const detail = data.detail;
      throw new Error(typeof detail === "string" ? detail
        : detail && typeof detail === "object" ? JSON.stringify(detail)
          : `Request failed with HTTP ${response.status}.`);
    }
    return data;
  }

  async function getJson(path, signal) {
    let response;
    try {
      response = await fetch(`${API_BASE_URL}${path}`, {
        headers: { Accept: "application/json" },
        signal,
      });
    } catch (error) {
      throw new Error(`Could not reach FastAPI at ${API_BASE_URL}. Check that the server is running and the API base URL is correct.`);
    }

    let data;
    try {
      const body = await response.text();
      data = body ? JSON.parse(body) : {};
    } catch (error) {
      throw new Error(`The API returned an unreadable response (HTTP ${response.status}).`);
    }
    if (!response.ok) {
      const detail = data.detail;
      throw new Error(typeof detail === "string" ? detail
        : detail && typeof detail === "object" ? JSON.stringify(detail)
          : `Request failed with HTTP ${response.status}.`);
    }
    return data;
  }

  function setInventoryLoading() {
    el.inventoryStatus.textContent = "Loading";
    el.inventoryError.hidden = true;
    el.orders.innerHTML = '<tr><td class="empty-cell" colspan="7">Loading pending orders…</td></tr>';
    el.drivers.innerHTML = '<tr><td class="empty-cell" colspan="6">Loading eligible drivers…</td></tr>';
    el.vehicles.innerHTML = '<tr><td class="empty-cell" colspan="6">Loading eligible vehicles…</td></tr>';
    el.orderCount.textContent = "…";
    el.driverCount.textContent = "…";
    el.vehicleCount.textContent = "…";
    el.ordersPagination.textContent = "Loading order details…";
    el.loadMoreOrders.hidden = true;
  }

  function showInventoryError(message) {
    el.inventoryStatus.textContent = "Unavailable";
    el.inventoryError.textContent = message;
    el.inventoryError.hidden = false;
  }

  function renderWarehouseDirectory(warehouses) {
    if (!warehouses.length) {
      el.warehouseDirectory.innerHTML = '<div class="inventory-message">No warehouses were returned by the database.</div>';
      return;
    }
    el.warehouseDirectory.innerHTML = warehouses.map((warehouse) => {
      const coordinates = validPoint(warehouse)
        ? `${number(warehouse.latitude, 5)}, ${number(warehouse.longitude, 5)}`
        : "Coordinates unavailable";
      return `<article class="warehouse-card">
        <div class="warehouse-card-heading"><strong>${escapeHtml(warehouse.name)}</strong><span class="warehouse-state ${warehouse.is_active ? "active" : "inactive"}">${warehouse.is_active ? "Active" : "Inactive"}</span></div>
        <span class="warehouse-code">${escapeHtml(warehouse.code)}</span>
        <p>${escapeHtml(warehouse.address)}</p>
        <small>${coordinates}</small>
      </article>`;
    }).join("");
  }

  function renderDashboardSummary(summary) {
    el.summaryWarehouses.textContent = number(summary.total_warehouses);
    el.summaryPending.textContent = number(summary.total_pending_orders);
    el.summaryCoordinates.textContent = number(summary.pending_orders_with_valid_coordinates);
    el.summaryVehicles.textContent = number(summary.total_active_vehicles);
    el.summaryDrivers.textContent = number(summary.total_drivers);
    el.summaryAvailableDrivers.textContent = number(summary.available_drivers);
    renderWarehouseDirectory(Array.isArray(summary.warehouses) ? summary.warehouses : []);

    const activeWarehouses = (summary.warehouses || []).filter((warehouse) => warehouse.is_active);
    el.warehouse.innerHTML = activeWarehouses.length
      ? activeWarehouses.map((warehouse) => `<option value="${escapeHtml(warehouse.id)}">${escapeHtml(warehouse.code)} — ${escapeHtml(warehouse.name)}</option>`).join("")
      : '<option value="">No active warehouses available</option>';
    el.warehouse.disabled = !activeWarehouses.length;
    return activeWarehouses;
  }

  function formatDateTime(value) {
    if (!value) return "—";
    const date = new Date(value);
    return Number.isNaN(date.getTime()) ? "—" : date.toLocaleString();
  }

  function renderInventory(inventory, append) {
    const previousOrders = append && inventoryData ? inventoryData.pending_orders : [];
    inventoryData = {
      ...inventory,
      pending_orders: [...previousOrders, ...(inventory.pending_orders || [])],
    };
    const warehouse = inventory.warehouse;
    const coordinates = validPoint(warehouse)
      ? `${number(warehouse.latitude, 5)}, ${number(warehouse.longitude, 5)}`
      : "Coordinates unavailable";
    el.inventoryTitle.textContent = `${warehouse.name} · ${warehouse.code}`;
    el.inventorySubtitle.textContent = `${warehouse.address} · ${coordinates} · ${warehouse.is_active ? "Active" : "Inactive"}`;
    el.inventoryStatus.textContent = "Live";
    el.inventoryError.hidden = true;
    el.orderCount.textContent = number(inventory.total_pending_orders);
    el.driverCount.textContent = number(inventory.eligible_drivers.length);
    el.vehicleCount.textContent = number(inventory.eligible_vehicle_count);

    if (inventoryData.pending_orders.length) {
      el.orders.innerHTML = inventoryData.pending_orders.map((order) => {
        const orderCoordinates = validPoint(order)
          ? `${number(order.latitude, 5)}, ${number(order.longitude, 5)}`
          : "Coordinates unavailable";
        const window = order.window_earliest || order.window_latest
          ? `${formatDateTime(order.window_earliest)} – ${formatDateTime(order.window_latest)}`
          : "No delivery window";
        return `<tr><td><span class="assignment-id">${escapeHtml(order.id)}</span></td>
          <td>${escapeHtml(order.recipient_name)}</td><td>${escapeHtml(order.delivery_address)}</td>
          <td>${orderCoordinates}</td><td>${load(order.weight_kg, 1, "kg")}</td>
          <td>${load(order.volume_m3, 1, "m³")}</td><td>${escapeHtml(window)}</td></tr>`;
      }).join("");
    } else {
      el.orders.innerHTML = '<tr><td class="empty-cell" colspan="7">No pending orders for this warehouse.</td></tr>';
    }

    const drivers = inventory.eligible_drivers || [];
    el.drivers.innerHTML = drivers.length ? drivers.map((driver) => {
      const shift = driver.shift_start || driver.shift_end
        ? `${driver.shift_start || "—"} – ${driver.shift_end || "—"}`
        : "Not specified";
      return `<tr><td><span class="assignment-id">${escapeHtml(driver.driver_id)}</span></td>
        <td>${escapeHtml(driver.status)}</td><td><span class="assignment-id">${escapeHtml(driver.vehicle_id)}</span></td>
        <td>${escapeHtml(driver.vehicle_type)}</td><td>${escapeHtml(shift)}</td>
        <td>${load(driver.capacity_weight_kg, 1, "kg")} / ${load(driver.capacity_volume_m3, 1, "m³")}</td></tr>`;
    }).join("") : '<tr><td class="empty-cell" colspan="6">No eligible drivers for this warehouse.</td></tr>';

    const vehicles = inventory.eligible_vehicles || [];
    el.vehicles.innerHTML = vehicles.length ? vehicles.map((vehicle) => {
      const driverNames = vehicle.drivers.map((driver) => driver.driver_id).join(", ");
      return `<tr><td><span class="assignment-id">${escapeHtml(vehicle.vehicle_id)}</span></td>
        <td>${escapeHtml(vehicle.registration_number)}</td><td>${escapeHtml(vehicle.vehicle_type)}</td>
        <td>${escapeHtml(driverNames || "—")}</td>
        <td>${load(vehicle.capacity_weight_kg, 1, "kg")}</td>
        <td>${load(vehicle.capacity_volume_m3, 1, "m³")}</td></tr>`;
    }).join("") : '<tr><td class="empty-cell" colspan="6">No eligible vehicles for this warehouse.</td></tr>';

    const loadedCount = inventoryData.pending_orders.length;
    el.ordersPagination.textContent = `Showing ${number(loadedCount)} of ${number(inventory.total_pending_orders)} pending orders · ${number(inventory.prepared_orders)} pass routing input checks`;
    el.loadMoreOrders.hidden = loadedCount >= inventory.total_pending_orders;
  }

  async function loadWarehouseInventory(warehouseId, append = false) {
    if (!warehouseId) return;
    const requestId = ++inventoryRequest;
    const offset = append && inventoryData ? inventoryData.pending_orders.length : 0;
    if (!append) {
      inventoryData = null;
      setInventoryLoading();
    } else {
      el.loadMoreOrders.disabled = true;
      el.loadMoreOrders.textContent = "Loading…";
    }
    try {
      const inventory = await getJson(
        `${INVENTORY_PATH}/${encodeURIComponent(warehouseId)}/inventory?limit=${ORDER_PAGE_SIZE}&offset=${offset}`,
      );
      if (requestId !== inventoryRequest) return;
      renderInventory(inventory, append);
    } catch (error) {
      if (requestId !== inventoryRequest) return;
      showInventoryError(messageOf(error));
      if (!append) {
        el.orders.innerHTML = '<tr><td class="empty-cell" colspan="7">Order details could not be loaded.</td></tr>';
        el.drivers.innerHTML = '<tr><td class="empty-cell" colspan="6">Driver details could not be loaded.</td></tr>';
        el.vehicles.innerHTML = '<tr><td class="empty-cell" colspan="6">Vehicle details could not be loaded.</td></tr>';
        el.ordersPagination.textContent = "Inventory is unavailable.";
      }
    } finally {
      if (requestId === inventoryRequest) {
        el.loadMoreOrders.disabled = false;
        el.loadMoreOrders.textContent = "Load more orders";
      }
    }
  }

  async function loadDashboard() {
    try {
      const summary = await getJson(DASHBOARD_SUMMARY_PATH);
      el.dashboardError.hidden = true;
      const activeWarehouses = renderDashboardSummary(summary);
      if (activeWarehouses.length) {
        await loadWarehouseInventory(activeWarehouses[0].id);
      } else {
        el.inventoryStatus.textContent = "No active warehouses";
        el.orders.innerHTML = '<tr><td class="empty-cell" colspan="7">No active warehouses are available.</td></tr>';
        el.drivers.innerHTML = '<tr><td class="empty-cell" colspan="6">No active warehouses are available.</td></tr>';
        el.vehicles.innerHTML = '<tr><td class="empty-cell" colspan="6">No active warehouses are available.</td></tr>';
      }
    } catch (error) {
      const message = messageOf(error);
      el.dashboardError.textContent = message;
      el.dashboardError.hidden = false;
      el.warehouse.innerHTML = '<option value="">Warehouse data could not be loaded</option>';
      el.warehouse.disabled = true;
      el.warehouseDirectory.innerHTML = '<div class="inventory-message">Warehouse information is unavailable.</div>';
      el.inventoryStatus.textContent = "Unavailable";
      showInventoryError(message);
      [
        el.summaryWarehouses, el.summaryPending, el.summaryCoordinates,
        el.summaryVehicles, el.summaryDrivers, el.summaryAvailableDrivers,
      ].forEach((element) => { element.textContent = "N/A"; });
    }
  }

  function validPoint(point) {
    return point && point.latitude !== null && point.latitude !== undefined && point.latitude !== ""
      && point.longitude !== null && point.longitude !== undefined && point.longitude !== ""
      && Number.isFinite(Number(point.latitude))
      && Number.isFinite(Number(point.longitude))
      && Math.abs(Number(point.latitude)) <= 90 && Math.abs(Number(point.longitude)) <= 180;
  }

  function directionsUrl(origin, destination, waypoints) {
    const params = new URLSearchParams({
      api: "1",
      origin: `${Number(origin.latitude)},${Number(origin.longitude)}`,
      destination: `${Number(destination.latitude)},${Number(destination.longitude)}`,
      travelmode: "driving",
    });
    if (waypoints.length) {
      params.set("waypoints", waypoints.map((point) =>
        `${Number(point.latitude)},${Number(point.longitude)}`).join("|"));
    }
    return `https://www.google.com/maps/dir/?${params.toString()}`;
  }

  function buildDirectionsSegments(route, warehouseLocation) {
    const stops = route && Array.isArray(route.stops) ? route.stops : [];
    if (!validPoint(warehouseLocation) || stops.length < 2
      || !stops[0] || !stops[stops.length - 1]
      || stops[0].type !== "warehouse"
      || stops[stops.length - 1].type !== "warehouse"
      || !validPoint(stops[0])
      || !validPoint(stops[stops.length - 1])
      || Number(stops[0].latitude) !== Number(warehouseLocation.latitude)
      || Number(stops[0].longitude) !== Number(warehouseLocation.longitude)) {
      return null;
    }

    const destinations = stops.slice(1);
    if (destinations.slice(0, -1).some((stop) =>
      stop.type !== "order" || !stop.order_id || !validPoint(stop))) {
      return null;
    }
    if (!destinations.length || destinations[destinations.length - 1].type !== "warehouse") {
      return null;
    }

    const segments = [];
    let origin = warehouseLocation;
    let nextStopIndex = 0;

    while (nextStopIndex < destinations.length) {
      const maxStops = Math.min(4, destinations.length - nextStopIndex);
      let segment = null;

      for (let stopCount = maxStops; stopCount >= 1; stopCount -= 1) {
        const segmentStops = destinations.slice(nextStopIndex, nextStopIndex + stopCount);
        const destination = segmentStops[segmentStops.length - 1];
        if (!validPoint(destination)) continue;
        const waypoints = segmentStops.slice(0, -1);
        const url = directionsUrl(origin, destination, waypoints);
        if (url.length <= 2048) {
          segment = { url, destination, stopCount };
          break;
        }
      }

      if (!segment) return null;
      segments.push(segment);
      origin = segment.destination;
      nextStopIndex += segment.stopCount;
    }

    return segments;
  }

  function renderDirectionsAction(route, warehouseLocation) {
    const segments = buildDirectionsSegments(route, warehouseLocation);
    if (!segments) {
      return '<span class="directions-unavailable" title="This route is missing valid warehouse or delivery coordinates.">Unavailable</span>';
    }
    return `<div class="directions-actions">${segments.map((segment, index) => {
      const label = segments.length === 1
        ? "Get Directions" : `Directions ${index + 1} of ${segments.length}`;
      return `<a class="directions-link" href="${escapeHtml(segment.url)}" target="_blank" rel="noopener noreferrer">${label}</a>`;
    }).join("")}</div>`;
  }

  function clearMap() {
    mapLayers.forEach((layer) => layer.remove());
    mapLayers = [];
  }

  function renderGlobalOrderList(element, orders, emptyText) {
    const records = Array.isArray(orders) ? orders : [];
    element.innerHTML = records.length
      ? records.map((order) => {
        const reason = order.reason ? ` · ${escapeHtml(order.reason)}` : "";
        return `<li><span class="assignment-id">${escapeHtml(order.order_id || "ID unavailable")}</span>${reason}</li>`;
      }).join("")
      : `<li class="global-empty-item">${escapeHtml(emptyText)}</li>`;
  }

  function globalEngineStatus(state) {
    if (state === "completed") return "Successful";
    if (state === "partial") return "Partially successful";
    if (state === "failed") return "Failed";
    return "Not run";
  }

  function routeUsesTripDepot(route, homeLocation) {
    const stops = route && Array.isArray(route.stops) ? route.stops : [];
    const start = stops[0];
    const end = stops[stops.length - 1];
    return stops.length >= 2 && validPoint(homeLocation)
      && start && end
      && start.type === "warehouse" && end.type === "warehouse"
      && validPoint(start) && validPoint(end)
      && Number(start.latitude) === Number(homeLocation.latitude)
      && Number(start.longitude) === Number(homeLocation.longitude)
      && Number(end.latitude) === Number(homeLocation.latitude)
      && Number(end.longitude) === Number(homeLocation.longitude);
  }

  function globalEngineCard(
    trip,
    result,
    engineKey,
    label,
    routeKey,
    distanceKey,
    durationKey,
    runtimeKey,
    showDirections = false,
  ) {
    const engineStatus = trip.optimizer_status && trip.optimizer_status[engineKey]
      ? trip.optimizer_status[engineKey] : "not_run";
    const metricsOnly = engineKey === "ortools_distance_only";
    const routes = routeKey && Array.isArray(result[routeKey])
      ? result[routeKey] : [];
    const route = routes[0] || null;
    const stops = route && Array.isArray(route.stops) ? route.stops : [];
    const orderStops = stops.filter((stop) => stop && stop.type === "order");
    const sequence = metricsOnly
      ? '<p class="global-engine-note">Metrics-only comparison; no separate stop sequence is returned.</p>'
      : route
        ? orderStops.length
          ? `<ol class="global-stop-sequence">${orderStops.map((stop) =>
            `<li><span class="assignment-id">${escapeHtml(stop.order_id || "Order ID unavailable")}</span></li>`,
          ).join("")}</ol>`
          : '<p class="global-engine-note">No delivery-stop sequence was returned.</p>'
        : `<p class="global-engine-note">${engineStatus === "completed"
          ? "Engine reported success but returned no route sequence."
          : "No route sequence returned by this engine."}</p>`;
    const errors = Array.isArray(trip.errors) ? trip.errors : [];
    const errorMarkup = errors.length
      ? `<ul class="global-engine-errors">${errors.map((error) =>
        `<li><strong>${escapeHtml(error.stage || "Optimization")}:</strong> ${escapeHtml(error.message || "No error detail returned.")}</li>`,
      ).join("")}</ul>`
      : "";
    const directions = showDirections
      ? route
        && routeUsesTripDepot(route, trip.home_warehouse_location)
        ? renderDirectionsAction(route, trip.home_warehouse_location)
        : '<span class="directions-unavailable">Directions unavailable: the route or its own home-depot coordinates are missing or invalid.</span>'
      : engineKey === "vroom"
        ? '<p class="global-engine-note">Map and Google Maps Directions unavailable: VROOM delivery-stop coordinates are not included in the global response.</p>'
        : metricsOnly
          ? '<p class="global-engine-note">No independent map or Google Maps Directions route is available for this metrics-only comparison.</p>'
          : "";

    return `<section class="global-engine-card">
      <div class="global-engine-heading">
        <h5>${escapeHtml(label)}</h5>
        <span class="global-engine-status" data-state="${escapeHtml(engineStatus)}">${escapeHtml(globalEngineStatus(engineStatus))}</span>
      </div>
      <div class="global-engine-metrics">
        <span>Distance <strong>${distance(route && isNumeric(route.distance_metres)
          ? route.distance_metres : result[distanceKey])}</strong></span>
        <span>Travel time <strong>${duration(route && isNumeric(route.duration_seconds)
          ? route.duration_seconds : result[durationKey])}</strong></span>
        <span>Runtime <strong>${runtime(result[runtimeKey])}</strong></span>
      </div>
      <div class="global-engine-sequence"><strong>${metricsOnly ? "Stop sequence" : "Returned stop sequence"}</strong>${sequence}</div>
      ${directions ? `<div class="global-engine-directions">${directions}</div>` : ""}
      ${errorMarkup}
    </section>`;
  }

  function clearGlobalMap() {
    globalMapLayers.forEach((layer) => layer.remove());
    globalMapLayers = [];
  }

  function initializeGlobalMap() {
    if (!window.L) return false;
    if (!globalMap) {
      globalMap = L.map(el.globalMapElement, {
        zoomControl: true,
        scrollWheelZoom: false,
      });
      L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", {
        attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors',
        maxZoom: 19,
      }).addTo(globalMap);
    }
    return true;
  }

  function renderGlobalMap(trips) {
    clearGlobalMap();
    el.globalVehicleLegend.innerHTML = "";
    el.globalMapMessage.hidden = true;
    const routedTrips = trips.filter((trip) =>
      trip.optimizer_status && trip.optimizer_status.ortools_hybrid === "completed",
    );
    if (!initializeGlobalMap()) {
      el.globalMapPlaceholder.hidden = false;
      el.globalMapPlaceholder.querySelector("strong").textContent = "Map library unavailable";
      el.globalMapPlaceholder.querySelector("span:last-child").textContent =
        "Connect to the internet to load Leaflet.";
      return;
    }

    if (!routedTrips.length) {
      el.globalMapPlaceholder.hidden = false;
      el.globalMapPlaceholder.querySelector("strong").textContent = "No verified OR-Tools routes";
      el.globalMapPlaceholder.querySelector("span:last-child").textContent =
        "VROOM sequences are listed below, but its delivery coordinates are not available for mapping.";
      return;
    }

    el.globalMapPlaceholder.hidden = true;
    const bounds = [];
    const addedWarehouses = new Set();
    const addedOrders = new Set();
    let incompleteRouteCount = 0;

    routedTrips.forEach((trip, tripIndex) => {
      const optimization = trip.optimization_result || {};
      const route = Array.isArray(optimization.ortools_routes)
        ? optimization.ortools_routes[0] : null;
      const home = trip.home_warehouse_location;
      if (!route || !validPoint(home)) {
        incompleteRouteCount += 1;
        return;
      }

      const stops = Array.isArray(route.stops) ? route.stops : [];
      const start = stops[0];
      const end = stops[stops.length - 1];
      const endpointsValid = stops.length >= 2
        && start && end
        && start.type === "warehouse" && end.type === "warehouse"
        && validPoint(start) && validPoint(end)
        && Number(start.latitude) === Number(home.latitude)
        && Number(start.longitude) === Number(home.longitude)
        && Number(end.latitude) === Number(home.latitude)
        && Number(end.longitude) === Number(home.longitude);
      const deliveryStops = stops.slice(1, -1);
      const sequenceValid = deliveryStops.every((stop) =>
        stop && stop.type === "order" && stop.order_id && validPoint(stop),
      );
      if (!endpointsValid || !sequenceValid) {
        incompleteRouteCount += 1;
        return;
      }

      const color = ROUTE_COLORS[tripIndex % ROUTE_COLORS.length];
      const tripLabel = `Vehicle ${trip.vehicle_id} · Trip ${trip.trip_sequence}`;
      el.globalVehicleLegend.insertAdjacentHTML(
        "beforeend",
        `<span class="route-key"><i style="background:${color}"></i>${escapeHtml(tripLabel)}</span>`,
      );

      const homePoint = [Number(home.latitude), Number(home.longitude)];
      bounds.push(homePoint);
      if (!addedWarehouses.has(String(trip.home_warehouse_id))) {
        addedWarehouses.add(String(trip.home_warehouse_id));
        const warehouseIcon = L.divIcon({
          className: "",
          html: '<span class="map-pin warehouse-pin"></span>',
          iconSize: [15, 15],
          iconAnchor: [7, 7],
        });
        globalMapLayers.push(L.marker(homePoint, { icon: warehouseIcon })
          .bindPopup(`<strong>Home warehouse</strong><br>${escapeHtml(trip.home_warehouse_id)}`)
          .addTo(globalMap));
      }

      const line = [homePoint];
      deliveryStops.forEach((stop) => {
        const orderId = String(stop.order_id);
        const point = [Number(stop.latitude), Number(stop.longitude)];
        line.push(point);
        bounds.push(point);
        if (addedOrders.has(orderId)) return;
        addedOrders.add(orderId);
        const icon = L.divIcon({
          className: "",
          html: `<span class="map-pin" style="background:${color}"></span>`,
          iconSize: [13, 13],
          iconAnchor: [6, 6],
        });
        globalMapLayers.push(L.marker(point, { icon })
          .bindPopup(`<strong>Delivery stop</strong><br>Order ${escapeHtml(orderId)}<br>${escapeHtml(tripLabel)}`)
          .addTo(globalMap));
      });
      line.push(homePoint);
      if (deliveryStops.length) {
        globalMapLayers.push(L.polyline(line, {
          color,
          weight: 3,
          opacity: .8,
          dashArray: "6 6",
        }).addTo(globalMap));
      }
    });

    if (!bounds.length) {
      el.globalMapPlaceholder.hidden = false;
      el.globalMapPlaceholder.querySelector("strong").textContent = "Route coordinates unavailable";
      el.globalMapPlaceholder.querySelector("span:last-child").textContent =
        "No complete OR-Tools stop sequence with valid home-depot coordinates was returned.";
      return;
    }

    globalMap.invalidateSize();
    globalMap.fitBounds(bounds, { padding: [24, 24], maxZoom: 13 });
    if (incompleteRouteCount) {
      el.globalMapMessage.textContent =
        `${incompleteRouteCount} OR-Tools trip(s) omitted from the map because their full stop sequence or home-depot coordinates were invalid.`;
      el.globalMapMessage.hidden = false;
    }
  }

  function renderGlobalTrip(trip, warehousesById) {
    const warehouse = warehousesById.get(String(trip.home_warehouse_id));
    const homeName = warehouse
      ? `${warehouse.code} — ${warehouse.name}`
      : trip.home_warehouse_id;
    const orders = Array.isArray(trip.order_ids) ? trip.order_ids : [];
    const optimization = trip.optimization_result || {};
    const tripErrors = Array.isArray(trip.errors) ? trip.errors : [];
    const tripStatus = trip.optimization_status || "failed";
    const plannedSequence = orders.length
      ? `<ol class="global-planned-orders">${orders.map((orderId) =>
        `<li><span class="assignment-id">${escapeHtml(orderId)}</span></li>`,
      ).join("")}</ol>`
      : "<p>No assigned order IDs returned.</p>";

    return `<article class="global-trip-card">
      <div class="global-trip-heading">
        <div><h4>Trip ${number(trip.trip_sequence)} <span class="assignment-id">${escapeHtml(trip.vehicle_id)}</span></h4>
          <p>Home warehouse: ${escapeHtml(homeName)} · Driver: <span class="assignment-id">${escapeHtml(trip.driver_id)}</span></p></div>
        <span class="global-trip-status" data-state="${escapeHtml(tripStatus)}">${escapeHtml(globalEngineStatus(tripStatus))}</span>
      </div>
      <div class="global-trip-metrics">
        <span>${number(orders.length)} orders</span>
        <span>Weight ${load(trip.total_weight_grams, 1000, "kg")} · ${number(trip.weight_utilization_percent, 1)}% used</span>
        <span>Volume ${load(trip.total_volume_cm3, 1_000_000, "m³")} · ${number(trip.volume_utilization_percent, 1)}% used</span>
      </div>
      <div class="global-planned-sequence"><strong>Planned order sequence</strong>${plannedSequence}</div>
      ${tripErrors.length ? `<ul class="global-trip-errors">${tripErrors.map((error) =>
        `<li><strong>${escapeHtml(error.stage || "Optimization")}:</strong> ${escapeHtml(error.message || "No error detail returned.")}</li>`,
      ).join("")}</ul>` : ""}
      <div class="global-engine-grid">
        ${globalEngineCard(
          trip,
          optimization,
          "ortools_distance_only",
          "OR-Tools + GLS · Distance only",
          null,
          "ortools_distance_only_metres",
          "ortools_distance_only_duration_seconds",
          "ortools_distance_only_runtime_seconds",
        )}
        ${globalEngineCard(
          trip,
          optimization,
          "ortools_hybrid",
          "OR-Tools + GLS · Hybrid",
          "ortools_routes",
          "hybrid_distance_metres",
          "hybrid_duration_seconds",
          "hybrid_runtime_seconds",
          true,
        )}
        ${globalEngineCard(
          trip,
          optimization,
          "vroom",
          "VROOM",
          "vroom_routes",
          "vroom_distance_metres",
          "vroom_duration_seconds",
          "vroom_runtime_seconds",
        )}
      </div>
    </article>`;
  }

  function renderGlobalPreview(data) {
    const counts = data.counts || {};
    const coverage = data.order_coverage || {};
    const trips = Array.isArray(data.trips) ? [...data.trips] : [];
    const warehousesById = new Map(
      (Array.isArray(data.warehouses) ? data.warehouses : [])
        .map((warehouse) => [String(warehouse.id), warehouse]),
    );
    const optimizationFailedIds = Array.isArray(coverage.optimization_failed_order_ids)
      ? coverage.optimization_failed_order_ids : [];
    const partiallyOptimizedIds = Array.isArray(coverage.partially_optimized_order_ids)
      ? coverage.partially_optimized_order_ids : [];

    el.globalActivePending.textContent = number(
      counts.pending_orders ?? coverage.active_pending_order_count ?? coverage.pending_order_count,
    );
    el.globalPrepared.textContent = number(counts.prepared_orders);
    el.globalRejected.textContent = number(counts.rejected_orders);
    el.globalUnassigned.textContent = number(counts.unassigned_orders);
    el.globalInactive.textContent = number(counts.inactive_warehouse_orders
      ?? coverage.inactive_warehouse_order_count);
    el.globalOptimizationFailed.textContent = number(optimizationFailedIds.length);
    el.globalPartialOrders.textContent = `${number(partiallyOptimizedIds.length)} partially optimized`;
    el.globalCoverageNote.textContent =
      "Prepared orders is a processing-stage count; an order may later be unassigned or optimization-failed, so do not add these summary cards together. Exact-once accounting applies to active-warehouse pending orders only. Inactive-warehouse orders remain separate and are not routed.";

    renderGlobalOrderList(
      el.globalUnassignedList,
      data.unassigned_orders,
      "No unassigned orders.",
    );
    renderGlobalOrderList(
      el.globalRejectedList,
      data.rejected_orders,
      "No preparation-rejected orders.",
    );
    renderGlobalOrderList(
      el.globalInactiveList,
      data.inactive_warehouse_orders,
      "No pending orders belong to inactive warehouses.",
    );

    trips.sort((first, second) =>
      String(first.vehicle_id).localeCompare(String(second.vehicle_id))
      || Number(first.trip_sequence) - Number(second.trip_sequence),
    );
    const tripsByVehicle = new Map();
    trips.forEach((trip) => {
      const vehicleId = String(trip.vehicle_id || "Vehicle unavailable");
      const vehicleTrips = tripsByVehicle.get(vehicleId) || [];
      vehicleTrips.push(trip);
      tripsByVehicle.set(vehicleId, vehicleTrips);
    });
    el.globalVehicles.innerHTML = tripsByVehicle.size
      ? [...tripsByVehicle.entries()].map(([vehicleId, vehicleTrips]) =>
        `<section class="global-vehicle-group"><h4>Vehicle <span class="assignment-id">${escapeHtml(vehicleId)}</span></h4>
          ${vehicleTrips.map((trip) => renderGlobalTrip(trip, warehousesById)).join("")}</section>`,
      ).join("")
      : '<p class="global-empty-trips">No trips were planned. Review unassigned and rejected orders above.</p>';

    renderGlobalMap(trips);

    const statusText = data.status === "global_optimization_preview_ready"
      ? "Global optimization completed."
      : "Global preview returned partial results. Review unassigned orders and per-engine statuses.";
    const allTripsFailed = trips.length > 0
      && trips.every((trip) => trip.optimization_status === "failed");
    const visualState = data.status === "global_optimization_preview_ready"
      ? "success" : allTripsFailed ? "error" : "partial";
    el.globalStatus.dataset.state = visualState;
    el.globalStatus.textContent = visualState === "success"
      ? "SUCCESS" : visualState === "error" ? "FAILED" : "PARTIAL";
    el.globalMessage.textContent = `${statusText} Exact-once coverage: ${
      coverage.exact_once === true ? "verified for active-warehouse pending orders." : "not verified."
    }`;
    if (coverage.exact_once !== true) {
      el.globalStatus.dataset.state = "error";
      el.globalStatus.textContent = "COVERAGE ERROR";
      el.globalMessage.textContent =
        "The API did not verify exact-once coverage for active-warehouse pending orders.";
    }
  }

  function resetGlobalPreviewDisplay() {
    el.globalActivePending.textContent = "—";
    el.globalPrepared.textContent = "—";
    el.globalRejected.textContent = "—";
    el.globalUnassigned.textContent = "—";
    el.globalInactive.textContent = "—";
    el.globalOptimizationFailed.textContent = "—";
    el.globalPartialOrders.textContent = "— partially optimized";
    el.globalUnassignedList.innerHTML = "";
    el.globalRejectedList.innerHTML = "";
    el.globalInactiveList.innerHTML = "";
    el.globalVehicles.innerHTML = "";
    el.globalMapMessage.hidden = true;
    el.globalVehicleLegend.innerHTML = "";
    clearGlobalMap();
    el.globalMapPlaceholder.hidden = false;
    el.globalMapPlaceholder.querySelector("strong").textContent = "Global preview loading";
    el.globalMapPlaceholder.querySelector("span:last-child").textContent =
      "Route and stop coordinates will appear when returned by the optimizer.";
  }

  function renderComparison(result) {
    const metricNumber = (value) => isNumeric(value) ? Number(value) : Number.NaN;
   const metrics = [
    {
        name: "Initial route",
        key: "initial",
        distance: metricNumber(result.initial_distance_metres),
        duration: metricNumber(result.initial_duration_seconds),
        runtime: null,
        improvement: isNumeric(result.initial_distance_metres) ? 0 : Number.NaN
    },
    {
        name: "2-opt",
        key: "two-opt",
        distance: metricNumber(result.optimized_distance_metres),
        duration: metricNumber(result.optimized_duration_seconds),
        runtime: metricNumber(result.two_opt_runtime_seconds),
        improvement: metricNumber(result.improvement_percent)
    },
    {
        name: "Original OR-Tools + GLS",
        key: "ortools-distance",
        distance: metricNumber(result.ortools_distance_only_metres),
        duration: metricNumber(result.ortools_distance_only_duration_seconds),
        runtime: metricNumber(result.ortools_distance_only_runtime_seconds),
        improvement: metricNumber(result.ortools_distance_only_improvement_percent)
    },
    {
        name: "Hybrid OR-Tools + GLS",
        key: "ortools-hybrid",
        distance: metricNumber(result.hybrid_distance_metres),
        duration: metricNumber(result.hybrid_duration_seconds),
        runtime: metricNumber(result.hybrid_runtime_seconds),
        improvement: metricNumber(result.hybrid_improvement_percent)
    },
    {
        name: "VROOM",
        key: "vroom",
        distance: metricNumber(result.vroom_distance_metres),
        duration: metricNumber(result.vroom_duration_seconds),
        runtime: metricNumber(result.vroom_runtime_seconds),
        improvement: Number(
            isNumeric(result.initial_distance_metres)
                && Number(result.initial_distance_metres) > 0
                && isNumeric(result.vroom_distance_metres)
                ? ((result.initial_distance_metres - result.vroom_distance_metres)
                    / result.initial_distance_metres) * 100
                : Number.NaN
        )
    }
];
    const maxDistance = Math.max(0, ...metrics.map((item) => item.distance).filter(Number.isFinite));
    el.chart.innerHTML = metrics.map((item) => {
      const width = maxDistance && Number.isFinite(item.distance) ? Math.max(2, item.distance / maxDistance * 100) : 0;
      return `<div class="chart-row"><span class="chart-label">${escapeHtml(item.name)}</span><span class="chart-track"><span class="chart-bar ${item.key}" style="display:block;width:${width}%"></span></span><span class="chart-value">${distance(item.distance)}</span></div>`;
    }).join("");
    el.comparison.innerHTML = metrics.map((item) => `<tr>
      <td><span class="algorithm-name"><i class="algorithm-dot ${item.key}"></i>${escapeHtml(item.name)}</span></td>
      <td>${distance(item.distance)}</td><td>${duration(item.duration)}</td>
      <td>${item.runtime === null ? "N/A" : runtime(item.runtime)}</td>
      <td>${isNumeric(item.improvement) ? `${number(item.improvement, 2)}%` : "N/A"}</td></tr>`).join("");
  }

  function warehouseTripRouteUsesDepot(route, home) {
    const stops = route && Array.isArray(route.stops) ? route.stops : [];
    if (!validPoint(home) || stops.length < 2) return false;
    const first = stops[0];
    const last = stops[stops.length - 1];
    const matchesHome = (point) => point && point.type === "warehouse"
      && validPoint(point)
      && Number(point.latitude) === Number(home.latitude)
      && Number(point.longitude) === Number(home.longitude);
    return matchesHome(first) && matchesHome(last)
      && stops.slice(1, -1).every((stop) =>
        stop && stop.type === "order" && stop.order_id && validPoint(stop));
  }

  function warehouseOutcomeList(element, records, emptyText) {
    const items = Array.isArray(records) ? records : [];
    element.innerHTML = items.length
      ? items.map((record) => {
        const orderId = record.order_id || "Order ID unavailable";
        const reason = record.reason || record.message || "No reason returned.";
        return `<li><span class="assignment-id">${escapeHtml(orderId)}</span> — ${escapeHtml(reason)}</li>`;
      }).join("")
      : `<li class="global-empty-item">${escapeHtml(emptyText)}</li>`;
  }

  function renderWarehousePlanSummary(data, trips) {
    const counts = data.counts || {};
    const coverage = data.order_coverage || {};
    const rejected = Array.isArray(data.rejected_orders) ? data.rejected_orders : [];
    const unassigned = Array.isArray(data.unassigned_orders) ? data.unassigned_orders : [];
    const failures = Array.isArray(data.optimization_failures)
      ? data.optimization_failures : [];
    const failedIds = Array.isArray(coverage.optimization_failed_order_ids)
      ? coverage.optimization_failed_order_ids : [];
    const partialIds = Array.isArray(coverage.partially_optimized_order_ids)
      ? coverage.partially_optimized_order_ids : [];
    const assignedCount = isNumeric(counts.assigned_orders)
      ? Number(counts.assigned_orders)
      : trips.reduce((total, trip) =>
        total + (Array.isArray(trip.order_ids) ? trip.order_ids.length : 0), 0);

    el.warehousePlanPending.textContent = number(counts.pending_orders);
    el.warehousePlanPrepared.textContent = number(counts.prepared_orders);
    el.warehousePlanAssigned.textContent = number(assignedCount);
    el.warehousePlanRejected.textContent = number(counts.rejected_orders ?? rejected.length);
    el.warehousePlanUnassigned.textContent = number(counts.unassigned_orders ?? unassigned.length);
    el.warehousePlanFailed.textContent = number(failedIds.length);
    el.warehousePlanPartial.textContent = `${number(partialIds.length)} partially optimized`;
    const exactOnce = coverage.exact_once === true
      && Number(coverage.pending_order_count) === Number(coverage.accounted_order_count);
    el.warehousePlanNote.textContent =
      `Prepared orders are a processing-stage count and may later be unassigned or optimization-failed. ` +
      `Stage counts overlap and must not be added together. Exact-once coverage for this warehouse's ` +
      `pending orders is ${exactOnce ? "verified." : "not verified."}`;

    warehouseOutcomeList(el.warehousePlanRejectedList, rejected, "No rejected orders.");
    warehouseOutcomeList(el.warehousePlanUnassignedList, unassigned, "No unassigned orders.");
    el.warehousePlanFailuresList.innerHTML = failures.length
      ? failures.map((failure) => {
        const orderIds = Array.isArray(failure.order_ids) ? failure.order_ids : [];
        const errors = Array.isArray(failure.errors) ? failure.errors : [];
        const detail = errors.map((error) =>
          `${error.stage || "Optimization"}: ${error.message || "No details returned."}`,
        ).join("; ");
        return `<li><strong>${escapeHtml(failure.trip_id || "Trip")}</strong> · ` +
          `${orderIds.map((id) => escapeHtml(id)).join(", ") || "Order IDs unavailable"} · ` +
          `${escapeHtml(detail || failure.optimization_status || "Optimization failed.")}</li>`;
      }).join("")
      : '<li class="global-empty-item">No optimization failures.</li>';
    return { counts, exactOnce, failedIds, partialIds, rejected, unassigned };
  }

  function warehouseTripMetric(trip, key, engine) {
    const statusValue = trip.optimizer_status && trip.optimizer_status[engine];
    const result = trip.optimization_result || {};
    return statusValue === "completed" && isNumeric(result[key])
      ? Number(result[key]) : null;
  }

  function aggregateWarehouseMetrics(trips, key, engine) {
    const values = trips.map((trip) => warehouseTripMetric(trip, key, engine))
      .filter((value) => value !== null);
    return values.length ? values.reduce((total, value) => total + value, 0) : null;
  }

  function renderWarehouseTripAssignments(trips) {
    const orderedTrips = [...trips].sort((first, second) =>
      String(first.vehicle_id).localeCompare(String(second.vehicle_id))
      || Number(first.trip_sequence) - Number(second.trip_sequence));
    const utilization = (value) => {
      const valid = isNumeric(value);
      const percent = valid ? Number(value) : 0;
      const width = Math.min(Math.max(percent, 0), 100);
      return `<span class="utilization-cell"><span class="utilization-value">${valid ? `${number(percent, 1)}%` : "N/A"}</span>` +
        `<span class="utilization-track"><span class="utilization-fill ${valid && percent >= 90 ? "high" : ""}" style="display:block;width:${width}%"></span></span></span>`;
    };
    const vehicleCount = new Set(orderedTrips.map((trip) => String(trip.vehicle_id))).size;
    el.assignmentCount.textContent = `${orderedTrips.length} trips · ${vehicleCount} vehicles`;
    setKpi(el.assignedKpi, number(vehicleCount));
    if (!orderedTrips.length) {
      el.assignments.innerHTML = '<tr><td class="empty-cell" colspan="12">No feasible trips were planned for this warehouse.</td></tr>';
      return;
    }

    el.assignments.innerHTML = orderedTrips.map((trip) => {
      const optimization = trip.optimization_result || {};
      const ortoolsRoute = Array.isArray(optimization.ortools_routes)
        ? optimization.ortools_routes[0] : null;
      const vroomRoute = Array.isArray(optimization.vroom_routes)
        ? optimization.vroom_routes[0] : null;
      const metricRoute = trip.optimizer_status
        && trip.optimizer_status.ortools_hybrid === "completed"
        ? ortoolsRoute
        : trip.optimizer_status && trip.optimizer_status.vroom === "completed"
          ? vroomRoute : null;
      const home = trip.home_warehouse_location;
      const directions = metricRoute && warehouseTripRouteUsesDepot(metricRoute, home)
        ? renderDirectionsAction(metricRoute, home)
        : '<span class="directions-unavailable" title="A complete route with valid home-depot and stop coordinates was not returned.">Unavailable</span>';
      const orderCount = Array.isArray(trip.order_ids) ? trip.order_ids.length : 0;
      const tripStatus = trip.optimization_status || "failed";
      return `<tr>
        <td><span class="assignment-id">${escapeHtml(trip.vehicle_id)}</span><span class="warehouse-trip-label">Trip ${number(trip.trip_sequence)}</span></td>
        <td><span class="assignment-id">${escapeHtml(trip.driver_id)}</span><span class="warehouse-trip-label">${escapeHtml(trip.home_warehouse_id)}</span></td>
        <td>${number(orderCount)}</td>
        <td>${load(trip.total_weight_grams, 1000, "kg")}</td>
        <td>${load(trip.capacity_weight_grams, 1000, "kg")}</td>
        <td>${utilization(trip.weight_utilization_percent)}</td>
        <td>${load(trip.total_volume_cm3, 1_000_000, "m³")}</td>
        <td>${load(trip.capacity_volume_cm3, 1_000_000, "m³")}</td>
        <td>${utilization(trip.volume_utilization_percent)}</td>
        <td>${metricRoute ? distance(metricRoute.distance_metres) : "N/A"}</td>
        <td>${metricRoute ? duration(metricRoute.duration_seconds) : "N/A"}</td>
        <td>${directions}<span class="warehouse-trip-optimizer">${escapeHtml(globalEngineStatus(tripStatus))}</span></td>
      </tr>`;
    }).join("");
  }

  function renderWarehouseTripSequence(trips) {
    const orderedTrips = [...trips].sort((first, second) =>
      String(first.vehicle_id).localeCompare(String(second.vehicle_id))
      || Number(first.trip_sequence) - Number(second.trip_sequence));
    const orderDetails = new Map(
      (inventoryData && Array.isArray(inventoryData.pending_orders)
        ? inventoryData.pending_orders : [])
        .map((order) => [String(order.id), order]),
    );
    const rows = [];
    orderedTrips.forEach((trip) => {
      const optimization = trip.optimization_result || {};
      const engineResults = [
        { key: "ortools_hybrid", label: "OR-Tools + GLS", field: "ortools_routes" },
        { key: "vroom", label: "VROOM", field: "vroom_routes" },
      ];
      let renderedRoute = false;
      engineResults.forEach((engine) => {
        const state = trip.optimizer_status && trip.optimizer_status[engine.key]
          ? trip.optimizer_status[engine.key] : null;
        const routes = Array.isArray(optimization[engine.field])
          ? optimization[engine.field] : [];
        const route = routes[0];
        if (state !== "completed" || !route || !Array.isArray(route.stops)) {
          const errors = (Array.isArray(trip.errors) ? trip.errors : [])
            .filter((error) => String(error.stage || "").includes(engine.key))
            .map((error) => error.message)
            .filter(Boolean);
          rows.push(`<tr><td><span class="assignment-id">${escapeHtml(trip.vehicle_id)}</span><span class="warehouse-trip-label">Trip ${number(trip.trip_sequence)}</span></td>` +
            `<td>${escapeHtml(engine.label)}<span class="warehouse-trip-optimizer">${escapeHtml(state ? globalEngineStatus(state) : "Missing result")}</span></td>` +
            `<td colspan="4">${escapeHtml(errors.join("; ") || "No valid optimizer sequence was returned.")}</td></tr>`);
          return;
        }

        renderedRoute = true;
        let visit = 0;
        route.stops.forEach((stop) => {
          if (!stop || stop.type !== "order" || !stop.order_id) return;
          visit += 1;
          const orderId = String(stop.order_id);
          const details = orderDetails.get(orderId);
          const point = validPoint(stop) ? stop : null;
          const location = point
            ? `${number(point.latitude, 5)}, ${number(point.longitude, 5)}`
            : "Coordinates unavailable";
          rows.push(`<tr><td><span class="assignment-id">${escapeHtml(trip.vehicle_id)}</span><span class="warehouse-trip-label">Trip ${number(trip.trip_sequence)}</span></td>` +
            `<td>${escapeHtml(engine.label)} · ${visit}</td>` +
            `<td><span class="assignment-id">${escapeHtml(orderId)}</span></td><td>${location}</td>` +
            `<td>${details ? load(details.weight_kg, 1, "kg") : "N/A"}</td>` +
            `<td>${details ? load(details.volume_m3, 1, "m³") : "N/A"}</td></tr>`);
        });
      });

      if (!renderedRoute) {
        (Array.isArray(trip.order_ids) ? trip.order_ids : []).forEach((orderId, index) => {
          const details = orderDetails.get(String(orderId));
          const point = details && validPoint(details) ? details : null;
          const location = point
            ? `${number(point.latitude, 5)}, ${number(point.longitude, 5)}`
            : "Coordinates unavailable";
          rows.push(`<tr><td><span class="assignment-id">${escapeHtml(trip.vehicle_id)}</span><span class="warehouse-trip-label">Trip ${number(trip.trip_sequence)}</span></td>` +
            `<td>Allocation only · ${index + 1}</td><td><span class="assignment-id">${escapeHtml(orderId)}</span></td>` +
            `<td>${location}</td><td>${details ? load(details.weight_kg, 1, "kg") : "N/A"}</td>` +
            `<td>${details ? load(details.volume_m3, 1, "m³") : "N/A"}</td></tr>`);
        });
      }
    });
    el.sequence.innerHTML = rows.length
      ? rows.join("")
      : '<tr><td class="empty-cell" colspan="6">No delivery stops were planned for this warehouse.</td></tr>';
  }

  function renderWarehouseTripMap(trips) {
    clearMap();
    el.vehicleLegend.innerHTML = "";
    if (!window.L) {
      el.mapPlaceholder.hidden = false;
      el.mapPlaceholder.querySelector("strong").textContent = "Map library unavailable";
      el.mapPlaceholder.querySelector("span:last-child").textContent = "Connect to the internet to load Leaflet.";
      return;
    }
    if (!map) {
      map = L.map(el.mapElement, { zoomControl: true, scrollWheelZoom: false });
      L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", {
        attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors',
        maxZoom: 19,
      }).addTo(map);
    }

    const bounds = [];
    const addedWarehouses = new Set();
    const addedOrders = new Set();
    let invalidRoutes = 0;
    trips.forEach((trip, tripIndex) => {
      const home = trip.home_warehouse_location;
      const optimization = trip.optimization_result || {};
      const route = Array.isArray(optimization.ortools_routes)
        ? optimization.ortools_routes[0] : null;
      if (!trip.optimizer_status || trip.optimizer_status.ortools_hybrid !== "completed"
        || !warehouseTripRouteUsesDepot(route, home)) {
        invalidRoutes += 1;
        return;
      }
      const color = ROUTE_COLORS[tripIndex % ROUTE_COLORS.length];
      const homePoint = [Number(home.latitude), Number(home.longitude)];
      const tripLabel = `Vehicle ${trip.vehicle_id} · Trip ${trip.trip_sequence}`;
      bounds.push(homePoint);
      el.vehicleLegend.insertAdjacentHTML("beforeend",
        `<span class="route-key"><i style="background:${color}"></i>${escapeHtml(tripLabel)}</span>`);
      if (!addedWarehouses.has(String(trip.home_warehouse_id))) {
        addedWarehouses.add(String(trip.home_warehouse_id));
        const warehouseIcon = L.divIcon({
          className: "",
          html: '<span class="map-pin warehouse-pin"></span>',
          iconSize: [15, 15],
          iconAnchor: [7, 7],
        });
        mapLayers.push(L.marker(homePoint, { icon: warehouseIcon })
          .bindPopup(`<strong>Home warehouse</strong><br>${escapeHtml(trip.home_warehouse_id)}`)
          .addTo(map));
      }
      const line = [homePoint];
      route.stops.slice(1, -1).forEach((stop) => {
        const latLng = [Number(stop.latitude), Number(stop.longitude)];
        line.push(latLng);
        bounds.push(latLng);
        const orderId = String(stop.order_id);
        if (addedOrders.has(orderId)) return;
        addedOrders.add(orderId);
        const icon = L.divIcon({
          className: "",
          html: `<span class="map-pin" style="background:${color}"></span>`,
          iconSize: [13, 13],
          iconAnchor: [6, 6],
        });
        mapLayers.push(L.marker(latLng, { icon })
          .bindPopup(`<strong>Delivery stop</strong><br>Order ${escapeHtml(orderId)}<br>${escapeHtml(tripLabel)}`)
          .addTo(map));
      });
      line.push(homePoint);
      mapLayers.push(L.polyline(line, {
        color, weight: 3, opacity: .8, dashArray: "6 6",
      }).addTo(map));
    });

    if (!bounds.length) {
      el.mapPlaceholder.hidden = false;
      el.mapPlaceholder.querySelector("strong").textContent = "Route coordinates unavailable";
      el.mapPlaceholder.querySelector("span:last-child").textContent =
        "No completed OR-Tools trip with valid home-depot and stop coordinates was returned.";
    } else {
      el.mapPlaceholder.hidden = true;
      map.invalidateSize();
      map.fitBounds(bounds, { padding: [24, 24], maxZoom: 13 });
    }
    if (invalidRoutes) {
      el.vehicleLegend.insertAdjacentHTML("beforeend",
        `<span class="warehouse-trip-optimizer">${number(invalidRoutes)} trip(s) omitted because a valid OR-Tools route or depot coordinate was unavailable.</span>`);
    }
  }

  function renderWarehouseTripPreview(data) {
    const trips = Array.isArray(data.trips) ? [...data.trips] : [];
    trips.sort((first, second) =>
      String(first.vehicle_id).localeCompare(String(second.vehicle_id))
      || Number(first.trip_sequence) - Number(second.trip_sequence));
    el.warehousePlanSummary.hidden = false;
    const summary = renderWarehousePlanSummary(data, trips);
    renderInputSummary({
      orders_considered: summary.counts.pending_orders,
      jobs_prepared: summary.counts.prepared_orders,
      orders_rejected: Array.isArray(data.rejected_orders) ? data.rejected_orders : [],
      vehicles_prepared: summary.counts.eligible_vehicles,
    });
    renderWarehouseTripAssignments(trips);
    renderWarehouseTripSequence(trips);
    renderWarehouseTripMap(trips);

    const total = trips.reduce((sum, trip) => sum + (trip.order_ids || []).length, 0);
    const metric = (key, engine) => aggregateWarehouseMetrics(trips, key, engine);
    const initialDistance = trips.reduce((sum, trip) => {
      const value = isNumeric(trip.optimization_result && trip.optimization_result.initial_distance_metres)
        ? Number(trip.optimization_result.initial_distance_metres) : 0;
      return sum + value;
    }, 0);
    const optimizedDistance = metric("optimized_distance_metres", "ortools_hybrid");
    const hybridDistance = metric("hybrid_distance_metres", "ortools_hybrid");
    const ortoolsDistanceOnly = metric("ortools_distance_only_metres", "ortools_distance_only");
    const vroomDistance = metric("vroom_distance_metres", "vroom");
    renderComparison({
      initial_distance_metres: initialDistance || null,
      initial_duration_seconds: trips.reduce((sum, trip) =>
        sum + (isNumeric(trip.optimization_result && trip.optimization_result.initial_duration_seconds)
          ? Number(trip.optimization_result.initial_duration_seconds) : 0), 0) || null,
      optimized_distance_metres: optimizedDistance,
      optimized_duration_seconds: metric("optimized_duration_seconds", "ortools_hybrid"),
      two_opt_runtime_seconds: metric("two_opt_runtime_seconds", "ortools_hybrid"),
      improvement_percent: initialDistance > 0 && optimizedDistance !== null
        ? (initialDistance - optimizedDistance) / initialDistance * 100 : null,
      ortools_distance_only_metres: ortoolsDistanceOnly,
      ortools_distance_only_duration_seconds: metric("ortools_distance_only_duration_seconds", "ortools_distance_only"),
      ortools_distance_only_runtime_seconds: metric("ortools_distance_only_runtime_seconds", "ortools_distance_only"),
      ortools_distance_only_improvement_percent: initialDistance > 0 && ortoolsDistanceOnly !== null
        ? (initialDistance - ortoolsDistanceOnly) / initialDistance * 100 : null,
      hybrid_distance_metres: hybridDistance,
      hybrid_duration_seconds: metric("hybrid_duration_seconds", "ortools_hybrid"),
      hybrid_runtime_seconds: metric("hybrid_runtime_seconds", "ortools_hybrid"),
      hybrid_improvement_percent: initialDistance > 0 && hybridDistance !== null
        ? (initialDistance - hybridDistance) / initialDistance * 100 : null,
      vroom_distance_metres: vroomDistance,
      vroom_duration_seconds: metric("vroom_duration_seconds", "vroom"),
      vroom_runtime_seconds: metric("vroom_runtime_seconds", "vroom"),
    });
    setKpi(el.distanceKpi, distance(hybridDistance));
    setKpi(el.durationKpi, duration(metric("hybrid_duration_seconds", "ortools_hybrid")));
    setKpi(el.runtimeKpi, runtime(metric("hybrid_runtime_seconds", "ortools_hybrid")));
    setKpi(el.improvementKpi, initialDistance > 0 && hybridDistance !== null
      ? `${number((initialDistance - hybridDistance) / initialDistance * 100, 2)}%`
      : "N/A");

    const partialCount = summary.partialIds.length;
    const failureCount = summary.failedIds.length;
    const allSuccessful = data.status === "global_optimization_preview_ready"
      && summary.exactOnce && !summary.unassigned.length && !summary.rejected.length;
    if (allSuccessful) {
      clearError();
      status("success", "Complete warehouse plan ready",
        `${total} orders are distributed across ${trips.length} sequential trip(s) using ${new Set(trips.map((trip) => String(trip.vehicle_id))).size} vehicle(s).`);
    } else {
      const message = `Plan accounting: ${summary.exactOnce ? "exact-once verified" : "not verified"}; ` +
        `${number(summary.rejected.length)} rejected, ${number(summary.unassigned.length)} unassigned, ` +
        `${number(failureCount)} optimization-failed and ${number(partialCount)} partially optimized orders.`;
      if (summary.exactOnce) clearError();
      else showError(message);
      status(
        summary.exactOnce ? "partial" : "error",
        summary.exactOnce ? "Complete warehouse plan partially successful" : "Order accounting error",
        message,
      );
    }
  }

  function setWarehousePlanLoading() {
    el.warehousePlanSummary.hidden = false;
    [
      el.warehousePlanPending, el.warehousePlanPrepared, el.warehousePlanAssigned,
      el.warehousePlanRejected, el.warehousePlanUnassigned, el.warehousePlanFailed,
    ].forEach((element) => { element.textContent = "…"; });
    el.warehousePlanPartial.textContent = "Loading optimizer results…";
    el.warehousePlanNote.textContent =
      "Loading all pending orders for the selected warehouse in a read-only preview.";
    [
      el.warehousePlanRejectedList, el.warehousePlanUnassignedList,
      el.warehousePlanFailuresList,
    ].forEach((element) => {
      element.innerHTML = '<li class="global-empty-item">Loading…</li>';
    });
  }

  function messageOf(error) {
    return error instanceof Error ? error.message : "An unexpected error occurred while loading routing data.";
  }

  async function runGlobalPreview() {
    const request = beginGlobalPreviewRequest();
    el.globalResults.hidden = false;
    el.globalError.hidden = true;
    el.globalError.textContent = "";
    resetGlobalPreviewDisplay();
    el.globalStatus.dataset.state = "loading";
    el.globalStatus.textContent = "LOADING";
    el.globalMessage.textContent =
      "Preparing all active-warehouse pending orders and optimizing feasible trips…";

    try {
      const result = await postJson(
        GLOBAL_OPTIMIZE_PATH,
        {},
        request.controller.signal,
      );
      if (!isCurrentGlobalPreviewRequest(request)) return;
      renderGlobalPreview(result);
    } catch (error) {
      if (!isCurrentGlobalPreviewRequest(request)) return;
      const message = `Global routing preview failed: ${messageOf(error)}`;
      el.globalStatus.dataset.state = "error";
      el.globalStatus.textContent = "FAILED";
      el.globalMessage.textContent = "No new global preview results were loaded.";
      el.globalError.textContent = message;
      el.globalError.hidden = false;
    } finally {
      finishGlobalPreviewRequest(request);
    }
  }

  el.globalButton.addEventListener("click", runGlobalPreview);

  el.form.addEventListener("submit", async (event) => {
    event.preventDefault();
    clearError();
    const warehouseId = el.warehouse.value;
    if (!warehouseId) {
      const message = "Select an active warehouse before running the optimization preview.";
      showError(message);
      status("error", "Warehouse required", message);
      el.warehouse.focus();
      return;
    }

    const request = beginPreviewRequest();
    resetResultDisplay();
    setWarehousePlanLoading();
    status("loading", "Complete warehouse plan in progress",
      "Loading all pending orders for the selected warehouse and planning sequential trips…");
    try {
      const result = await postJson(
        WAREHOUSE_OPTIMIZE_PATH,
        { warehouse_id: warehouseId },
        request.controller.signal,
      );
      if (!isCurrentPreviewRequest(request)) return;
      renderWarehouseTripPreview(result);
    } catch (error) {
      if (!isCurrentPreviewRequest(request)) return;
      const message = `Complete warehouse planning failed: ${messageOf(error)}`;
      el.warehousePlanNote.textContent =
        "No complete warehouse plan was loaded. The read-only preview request failed.";
      [
        el.warehousePlanPending, el.warehousePlanPrepared, el.warehousePlanAssigned,
        el.warehousePlanRejected, el.warehousePlanUnassigned, el.warehousePlanFailed,
      ].forEach((element) => { element.textContent = "N/A"; });
      el.warehousePlanPartial.textContent = "Optimizer results unavailable";
      [
        el.warehousePlanRejectedList, el.warehousePlanUnassignedList,
        el.warehousePlanFailuresList,
      ].forEach((element) => {
        element.innerHTML = '<li class="global-empty-item">Plan unavailable.</li>';
      });
      showError(message);
      status("error", "Complete warehouse planning failed", message);
    } finally {
      finishPreviewRequest(request);
    }
  });

  el.warehouse.addEventListener("change", () => {
    invalidatePreviewRequests();
    resetResultDisplay();
    clearError();
    status("idle", "Warehouse selected", "Live inventory is loading. Run a preview when ready.");
    loadWarehouseInventory(el.warehouse.value);
  });
  el.loadMoreOrders.addEventListener("click", () => {
    loadWarehouseInventory(el.warehouse.value, true);
  });

  document.querySelectorAll(".inventory-tab").forEach((tab) => tab.addEventListener("click", () => {
    const selected = tab.dataset.tab;
    document.querySelectorAll(".inventory-tab").forEach((item) => {
      const active = item === tab;
      item.classList.toggle("active", active);
      item.setAttribute("aria-selected", String(active));
    });
    el.ordersTable.hidden = selected !== "orders";
    el.driversTable.hidden = selected !== "drivers";
    el.vehiclesTable.hidden = selected !== "vehicles";
    el.ordersPagination.hidden = selected !== "orders";
    el.loadMoreOrders.hidden = selected !== "orders"
      || !inventoryData
      || inventoryData.pending_orders.length >= inventoryData.total_pending_orders;
  }));
  loadDashboard();
  el.mobileMenu.addEventListener("click", () => {
    const open = el.sidebar.classList.toggle("is-open");
    el.mobileMenu.setAttribute("aria-expanded", String(open));
  });
  document.querySelectorAll(".nav-link, .brand").forEach((link) => link.addEventListener("click", () => el.sidebar.classList.remove("is-open")));
})();
