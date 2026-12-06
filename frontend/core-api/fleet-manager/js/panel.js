const state = {
  drivers: new Map(),
  routes: new Map(),
  durableDrivers: new Map(),
  durableRoutes: new Map(),
  warehouses: [],
  dispatchQueue: [],
  driverMarkers: new Map(),
  warehouseMarkers: new Map(),
  driverRows: new Map(),
  routeRows: new Map(),
  stopLayer: null,
  selectedRouteId: null,
  map: null,
  hasCentered: false,
  pendingMessages: [],
  frameRequested: false,
  reconnectDelay: 1000,
  reconnectTimer: null,
  heartbeat: null,
  socket: null,
  lastUpdateAt: null,
};

const elements = {
  connection: document.querySelector('#connection-state'),
  lastUpdate: document.querySelector('#last-update'),
  message: document.querySelector('#data-message'),
  mapMessage: document.querySelector('#map-message'),
  driverRows: document.querySelector('#driver-rows'),
  routeRows: document.querySelector('#route-rows'),
  routeDetail: document.querySelector('#route-detail'),
  alerts: document.querySelector('#alert-list'),
  alertCount: document.querySelector('#alert-count'),
  driverSummary: document.querySelector('#driver-summary'),
  routeSummary: document.querySelector('#route-summary'),
  warehouseGrid: document.querySelector('#warehouse-grid'),
  warehouseUpdated: document.querySelector('#warehouse-updated'),
  queueRows: document.querySelector('#queue-rows'),
  warehouseFilter: document.querySelector('#warehouse-filter'),
  search: document.querySelector('#driver-search'),
  filter: document.querySelector('#driver-filter'),
};

function setMessage(text, isError = false) {
  elements.message.textContent = text;
  elements.message.classList.toggle('is-error', isError);
}

function setConnection(label, kind) {
  elements.connection.className = `connection-state is-${kind}`;
  const dot = elements.connection.querySelector('.connection-dot');
  elements.connection.replaceChildren(dot, document.createTextNode(` ${label}`));
}

function mapWebSocketUrl() {
  const url = new URL('/api/control-tower/ws/fleet', window.location.href);
  if (url.protocol === 'https:') url.protocol = 'wss:';
  else if (url.protocol === 'http:') url.protocol = 'ws:';
  return url.toString();
}

function initializeMap() {
  if (!window.L) {
    elements.mapMessage.textContent = 'The map library could not be loaded. Driver and route lists will remain available.';
    return;
  }
  state.map = window.L.map('fleet-map', { preferCanvas: true }).setView([20.5937, 78.9629], 5);
  window.L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png', {
    maxZoom: 19,
    attribution: '&copy; <a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noreferrer">OpenStreetMap</a>',
  }).addTo(state.map);
  state.stopLayer = window.L.layerGroup().addTo(state.map);
}

function driverIcon(driver) {
  const marker = document.createElement('span');
  marker.className = `driver-marker${driver.stale ? ' is-stale' : ''}${driver.status === 'idle' ? ' is-idle' : ''}`;
  marker.textContent = `D ${String(driver.driver_id).slice(0, 8)}`;
  return window.L.divIcon({ className: '', html: marker, iconSize: null, iconAnchor: [12, 12] });
}

function validPoint(lat, lng) {
  return Number.isFinite(Number(lat)) && Number.isFinite(Number(lng))
    && Number(lat) >= -90 && Number(lat) <= 90
    && Number(lng) >= -180 && Number(lng) <= 180;
}

function upsertDriverMarker(driver) {
  if (!state.map || !validPoint(driver.lat, driver.lng)) return;
  const point = [Number(driver.lat), Number(driver.lng)];
  let marker = state.driverMarkers.get(driver.driver_id);
  if (!marker) {
    marker = window.L.marker(point, { icon: driverIcon(driver), keyboard: true });
    const tooltip = document.createElement('span');
    tooltip.textContent = `Driver ${driver.driver_id}`;
    marker.bindTooltip(tooltip);
    marker.addTo(state.map);
    state.driverMarkers.set(driver.driver_id, marker);
  } else {
    marker.setLatLng(point);
    marker.setIcon(driverIcon(driver));
  }
  if (!state.hasCentered) {
    state.map.setView(point, 12);
    state.hasCentered = true;
  }
}

function removeDriverMarker(driverId) {
  const marker = state.driverMarkers.get(driverId);
  if (marker && state.map) state.map.removeLayer(marker);
  state.driverMarkers.delete(driverId);
}

function renderWarehouseMarkers() {
  if (!state.map) return;
  for (const marker of state.warehouseMarkers.values()) state.map.removeLayer(marker);
  state.warehouseMarkers.clear();
  const points = [];
  for (const warehouse of state.warehouses) {
    if (!validPoint(warehouse.lat, warehouse.lng)) continue;
    const icon = document.createElement('span'); icon.className = 'warehouse-marker'; icon.textContent = warehouse.code;
    const marker = window.L.marker([Number(warehouse.lat), Number(warehouse.lng)], {
      icon: window.L.divIcon({ className: '', html: icon, iconSize: null, iconAnchor: [14, 14] }),
    }).addTo(state.map);
    const tooltip = document.createElement('strong'); tooltip.textContent = `${warehouse.name} · ${warehouse.is_active ? 'Active' : 'Inactive'}`;
    marker.bindTooltip(tooltip);
    state.warehouseMarkers.set(warehouse.warehouse_id, marker);
    points.push([Number(warehouse.lat), Number(warehouse.lng)]);
  }
  if (!state.hasCentered && points.length) {
    state.map.fitBounds(points, { padding: [35, 35], maxZoom: 10 }); state.hasCentered = true;
  }
}

function driverStateLabel(driver) {
  if (driver.stale) return ['Stale', 'is-stale'];
  const availability = driver.status || (driver.current_route_id ? 'on_route' : (driver.availability_status || ''));
  if (availability === 'on_route') return ['On route', 'is-on-route'];
  if (availability === 'assigned') return ['Route assigned', ''];
  if (availability === 'available') return ['Available', 'is-available'];
  if (availability === 'offline') return ['Offline', ''];
  if (availability === 'pending') return ['Pending approval', ''];
  if (availability === 'rejected') return ['Rejected', 'is-stale'];
  return ['Live · no route', ''];
}

function makeDriverRow(driver) {
  const row = document.createElement('tr');
  row.className = 'fleet-row';
  row.dataset.driverId = driver.driver_id;
  const id = document.createElement('td'); id.className = 'driver-name-cell';
  const status = document.createElement('td');
  const vehicle = document.createElement('td');
  const route = document.createElement('td'); route.className = 'id-cell';
  const ping = document.createElement('td'); ping.className = 'muted';
  row.append(id, status, vehicle, route, ping);
  state.driverRows.set(driver.driver_id, { row, id, status, vehicle, route, ping });
  return row;
}

function updateDriverRow(driver) {
  let row = state.driverRows.get(driver.driver_id);
  if (!row) {
    if (elements.driverRows.querySelector('.empty-state')) elements.driverRows.replaceChildren();
    makeDriverRow(driver);
    row = state.driverRows.get(driver.driver_id);
    elements.driverRows.append(row.row);
  }
  row.id.replaceChildren();
  const name = document.createElement('strong'); name.textContent = driver.driver_name || 'Driver';
  const id = document.createElement('small'); id.textContent = driver.driver_id;
  row.id.append(name, id);
  const [label, className] = driverStateLabel(driver);
  row.status.replaceChildren();
  const status = document.createElement('span'); status.className = `state-label ${className}`; status.textContent = label;
  row.status.append(status);
  const assignedVehicle = driver.vehicle || null;
  row.vehicle.textContent = assignedVehicle
    ? `${assignedVehicle.registration_number} · ${assignedVehicle.type} · ${assignedVehicle.max_weight_kg} kg / ${assignedVehicle.max_volume_m3} m³${assignedVehicle.is_active ? '' : ' · inactive'}`
    : 'No vehicle assigned';
  row.route.textContent = driver.current_route_id || '—';
  row.ping.textContent = driver.last_ping ? new Date(driver.last_ping).toLocaleTimeString() : '—';
  const filter = elements.filter.value;
  const filterStatus = driver.status === 'on_route' ? 'on_route' : (driver.availability_status || '');
  const query = elements.search.value.trim().toLowerCase();
  const searchText = `${driver.driver_id} ${driver.driver_name || ''} ${assignedVehicle?.registration_number || ''}`.toLowerCase();
  row.row.hidden = (filter === 'stale' ? !driver.stale : (filter !== 'all' && filterStatus !== filter))
    || !searchText.includes(query);
  upsertDriverMarker(driver);
}

function removeDriver(driverId) {
  state.drivers.delete(driverId);
  const row = state.driverRows.get(driverId);
  if (row) row.row.remove();
  state.driverRows.delete(driverId);
  removeDriverMarker(driverId);
}

function routeProgress(route) {
  const total = Math.max(0, Number(route.total) || 0);
  const done = Math.max(0, Number(route.done) || 0);
  const failed = Math.max(0, Number(route.failed) || 0);
  const percent = total ? Math.min(100, Math.round(((done + failed) / total) * 100)) : 0;
  const wrapper = document.createElement('div'); wrapper.className = 'route-progress';
  const label = document.createElement('span'); label.textContent = `${done} delivered · ${failed} failed · ${total} stops`;
  const track = document.createElement('div'); track.className = 'progress-track'; track.setAttribute('aria-label', `${percent}% route complete`);
  const fill = document.createElement('span'); fill.style.width = `${percent}%`; track.append(fill); wrapper.append(label, track);
  return wrapper;
}

function makeRouteRow(route) {
  const row = document.createElement('tr'); row.className = 'fleet-row';
  const idCell = document.createElement('td');
  const button = document.createElement('button'); button.className = 'route-select id-cell'; button.type = 'button';
  button.addEventListener('click', () => selectRoute(route.route_id)); idCell.append(button);
  const driver = document.createElement('td'); driver.className = 'id-cell';
  const progress = document.createElement('td');
  const status = document.createElement('td');
  row.append(idCell, driver, progress, status);
  state.routeRows.set(route.route_id, { row, button, driver, progress, status });
  return row;
}

function updateRouteRow(route) {
  let row = state.routeRows.get(route.route_id);
  if (!row) {
    if (elements.routeRows.querySelector('.empty-state')) elements.routeRows.replaceChildren();
    makeRouteRow(route);
    row = state.routeRows.get(route.route_id);
    elements.routeRows.append(row.row);
  }
  row.button.textContent = route.route_id;
  row.driver.textContent = route.driver_name || route.driver_id || '—';
  row.progress.replaceChildren(routeProgress(route));
  row.status.textContent = route.rescue_pending ? 'Rescue requested' : `v${route.version ?? 1}`;
  if (state.selectedRouteId === route.route_id) renderRouteDetail(route);
}

function selectRoute(routeId) {
  state.selectedRouteId = routeId;
  const route = state.routes.get(routeId);
  if (!route) return;
  renderRouteDetail(route);
  renderRouteStops(route);
}

function renderRouteStops(route) {
  if (!state.map || !state.stopLayer) return;
  state.stopLayer.clearLayers();
  const bounds = [];
  for (const stop of route.stops || []) {
    if (!validPoint(stop.lat, stop.lng)) continue;
    const sequence = Number(stop.sequence);
    const iconElement = document.createElement('span'); iconElement.className = 'stop-marker';
    iconElement.textContent = Number.isFinite(sequence) ? String(sequence) : '•';
    const marker = window.L.marker([Number(stop.lat), Number(stop.lng)], {
      icon: window.L.divIcon({ className: '', html: iconElement, iconSize: [25, 25], iconAnchor: [12, 12] }),
    });
    const popup = document.createElement('div');
    const title = document.createElement('strong'); title.textContent = `Stop ${Number.isFinite(sequence) ? sequence : ''}`;
    const order = document.createElement('p'); order.textContent = `Order ${stop.order_id}`;
    const eta = document.createElement('p'); eta.textContent = stop.eta ? `ETA ${new Date(stop.eta).toLocaleString()}` : 'ETA unavailable';
    popup.append(title, order, eta); marker.bindPopup(popup); marker.addTo(state.stopLayer);
    bounds.push([Number(stop.lat), Number(stop.lng)]);
  }
  if (bounds.length) state.map.fitBounds(bounds, { padding: [35, 35], maxZoom: 14 });
}

function renderRouteDetail(route) {
  elements.routeDetail.hidden = false;
  elements.routeDetail.replaceChildren();
  const heading = document.createElement('h3'); heading.textContent = `Route ${route.route_id} · version ${route.version ?? 1}`;
  const subheading = document.createElement('p'); subheading.className = 'muted';
  subheading.textContent = `Driver ${route.driver_name || route.driver_id || 'unknown'} · Vehicle ${route.vehicle_registration || route.vehicle_id || 'unknown'} · ${route.done || 0} delivered · ${route.failed || 0} failed`;
  const list = document.createElement('ol');
  for (const stop of route.stops || []) {
    const item = document.createElement('li');
    item.textContent = `Order ${stop.order_id} · ${stop.eta ? new Date(stop.eta).toLocaleString() : 'ETA unavailable'}`;
    list.append(item);
  }
  if (!list.children.length) {
    const empty = document.createElement('p'); empty.className = 'muted'; empty.textContent = 'No remaining stops in this route version.';
    elements.routeDetail.append(heading, subheading, empty);
  } else {
    elements.routeDetail.append(heading, subheading, list);
  }
}

function rebuildAlerts() {
  const alerts = [];
  for (const driver of state.drivers.values()) {
    if (driver.stale) alerts.push({ kind: 'stale', text: `Driver ${driver.driver_id} has not sent a recent location.` });
  }
  for (const route of state.routes.values()) {
    if (route.rescue_pending) alerts.push({ kind: 'rescue', text: `Rescue requested for route ${route.route_id}.` });
    for (const [orderId, reason] of Object.entries(route.failures || {})) {
      alerts.push({ kind: 'failed', text: `Order ${orderId} failed on route ${route.route_id}: ${reason}.` });
    }
  }
  const now = Date.now();
  for (const order of state.dispatchQueue) {
    if (order.status === 'attempt_failed') alerts.push({ kind: 'failed', text: `Order ${order.merchant_order_ref} needs delivery follow-up.` });
    if (order.window_latest && Date.parse(order.window_latest) < now) alerts.push({ kind: 'stale', text: `Order ${order.merchant_order_ref} is past its delivery window.` });
  }
  elements.alerts.replaceChildren();
  elements.alertCount.textContent = String(alerts.length);
  if (!alerts.length) {
    const empty = document.createElement('li'); empty.className = 'empty-state'; empty.textContent = 'No active alerts.'; elements.alerts.append(empty);
    return;
  }
  for (const alert of alerts) {
    const item = document.createElement('li'); item.className = `alert-${alert.kind}`; item.textContent = alert.text; elements.alerts.append(item);
  }
}

function updateMetrics() {
  const drivers = [...state.drivers.values()];
  document.querySelector('#metric-drivers').textContent = String(drivers.length);
  document.querySelector('#metric-on-route').textContent = String(drivers.filter((driver) => driver.current_route_id || driver.availability_status === 'on_route').length);
  document.querySelector('#metric-stale').textContent = String(drivers.filter((driver) => driver.stale).length);
  document.querySelector('#metric-routes').textContent = String(state.routes.size);
  const available = drivers.filter((driver) => driver.availability_status === 'available').length;
  elements.driverSummary.textContent = `${drivers.length} drivers · ${available} available in the durable roster · ${drivers.filter((driver) => driver.stale).length} stale locations.`;
  elements.routeSummary.textContent = `${state.routes.size} active route${state.routes.size === 1 ? '' : 's'}.`;
  const waiting = Number(state.orderCounts?.sent || 0) + Number(state.orderCounts?.pending || 0);
  document.querySelector('#metric-queue').textContent = String(waiting);
  document.querySelector('#metric-delivered').textContent = String(state.deliveredToday ?? '—');
  renderWarehouseCards();
  rebuildAlerts();
}

function mergeRouteData(base, live) {
  const route = { ...base, ...live };
  const stopsByOrder = new Map();
  for (const stop of [...(base?.stops || []), ...(live?.stops || [])]) {
    stopsByOrder.set(stop.order_id, { ...stopsByOrder.get(stop.order_id), ...stop,
      eta: stop.eta || stop.planned_arrival_at || stopsByOrder.get(stop.order_id)?.eta || null });
  }
  route.stops = [...stopsByOrder.values()].sort((a, b) => Number(a.sequence) - Number(b.sequence));
  route.total = live?.total ?? route.total_stops ?? route.stops.length;
  route.done = live?.done ?? route.stops.filter((stop) => ['delivered', 'failed', 'skipped'].includes(stop.status || stop.stop_status)).length;
  route.failed = live?.failed ?? route.stops.filter((stop) => (stop.status || stop.stop_status) === 'failed').length;
  return route;
}

function renderWarehouseCards() {
  const warehouses = state.warehouses || [];
  elements.warehouseGrid.replaceChildren();
  if (!warehouses.length) {
    const empty = document.createElement('p'); empty.className = 'empty-state';
    empty.textContent = 'No warehouse data is available.'; elements.warehouseGrid.append(empty); return;
  }
  for (const warehouse of warehouses) {
    const counts = warehouse.orders_by_status || {};
    const activeOrders = Object.entries(counts).reduce((sum, [status, count]) =>
      sum + (['sent', 'pending', 'assigned', 'out_for_delivery', 'attempt_failed'].includes(status) ? Number(count) : 0), 0);
    const activeRoutes = [...state.routes.values()].filter((route) => route.warehouse_id === warehouse.warehouse_id).length;
    const card = document.createElement('article'); card.className = 'warehouse-card';
    const heading = document.createElement('div'); heading.className = 'warehouse-card-heading';
    const title = document.createElement('div');
    const code = document.createElement('span'); code.className = 'eyebrow'; code.textContent = warehouse.code;
    const name = document.createElement('h3'); name.textContent = warehouse.name;
    title.append(code, name);
    const active = document.createElement('span'); active.className = `warehouse-active ${warehouse.is_active ? 'is-active' : ''}`;
    active.textContent = warehouse.is_active ? 'Active' : 'Inactive';
    heading.append(title, active);
    const address = document.createElement('p'); address.className = 'muted'; address.textContent = warehouse.address;
    const facts = document.createElement('div'); facts.className = 'warehouse-facts';
    for (const [label, value] of [['Active orders', activeOrders], ['Awaiting dispatch', Number(counts.pending || 0)], ['Active routes', activeRoutes]]) {
      const fact = document.createElement('div'); const strong = document.createElement('strong'); strong.textContent = String(value);
      const caption = document.createElement('span'); caption.textContent = label; fact.append(strong, caption); facts.append(fact);
    }
    card.append(heading, address, facts); elements.warehouseGrid.append(card);
  }
  const selected = elements.warehouseFilter.value;
  const options = [new Option('All warehouses', 'all'), ...warehouses.map((warehouse) => new Option(`${warehouse.code} · ${warehouse.name}`, warehouse.warehouse_id))];
  elements.warehouseFilter.replaceChildren(...options);
  if (options.some((option) => option.value === selected)) elements.warehouseFilter.value = selected;
}

function renderDispatchQueue() {
  elements.queueRows.replaceChildren();
  const selectedWarehouse = elements.warehouseFilter.value;
  const orders = selectedWarehouse === 'all' ? state.dispatchQueue : state.dispatchQueue.filter((order) => order.warehouse_id === selectedWarehouse);
  if (!orders.length) {
    const row = document.createElement('tr'); const cell = document.createElement('td');
    cell.colSpan = 6; cell.className = 'empty-state'; cell.textContent = 'No orders are waiting in the warehouse handoff queue.';
    row.append(cell); elements.queueRows.append(row); return;
  }
  for (const order of orders) {
    const row = document.createElement('tr');
    const values = [order.merchant_order_ref, order.merchant_name, order.warehouse_code || 'Unassigned', order.status,
      `${order.weight_kg} kg · ${order.volume_m3} m³`, new Date(order.created_at).toLocaleString()];
    for (const value of values) { const cell = document.createElement('td'); cell.textContent = String(value ?? '—'); row.append(cell); }
    elements.queueRows.append(row);
  }
}

async function refreshOperationalSnapshot() {
  try {
    const response = await fetch('/api/control-tower/snapshot', {
      headers: { Accept: 'application/json' }, credentials: 'same-origin', cache: 'no-store',
    });
    if (response.status === 401) {
      window.location.assign('/login?next=%2Ffleet-manager'); return;
    }
    if (!response.ok) throw new Error(`Operations snapshot failed (${response.status})`);
    const snapshot = await response.json();
    state.durableDrivers = new Map((snapshot.drivers || []).map((driver) => [driver.driver_id, driver]));
    state.durableRoutes = new Map((snapshot.routes || []).map((route) => [route.route_id, route]));
    state.warehouses = snapshot.warehouses || [];
    state.dispatchQueue = snapshot.dispatch_queue || [];
    state.orderCounts = snapshot.order_counts || {};
    state.deliveredToday = snapshot.delivered_today;
    elements.warehouseUpdated.textContent = `Updated ${new Date(snapshot.generated_at).toLocaleTimeString()}`;
    renderWarehouseMarkers();

    const liveDrivers = new Map([...state.drivers]);
    state.drivers.clear(); state.driverRows.clear();
    elements.driverRows.replaceChildren();
    for (const [driverId, durable] of state.durableDrivers) {
      const merged = { ...durable, ...(liveDrivers.get(driverId) || {}) };
      state.drivers.set(driverId, merged); updateDriverRow(merged);
    }
    for (const [driverId, live] of liveDrivers) {
      if (!state.drivers.has(driverId)) { state.drivers.set(driverId, live); updateDriverRow(live); }
    }
    const liveRoutes = new Map([...state.routes]);
    state.routes.clear(); state.routeRows.clear(); elements.routeRows.replaceChildren();
    for (const routeId of new Set([...state.durableRoutes.keys(), ...liveRoutes.keys()])) {
      const route = mergeRouteData(state.durableRoutes.get(routeId), liveRoutes.get(routeId));
      state.routes.set(routeId, route); updateRouteRow(route);
    }
    if (!state.drivers.size) {
      const row = document.createElement('tr'); const cell = document.createElement('td');
      cell.colSpan = 5; cell.className = 'empty-state'; cell.textContent = 'No active driver roster entries.'; row.append(cell); elements.driverRows.append(row);
    }
    if (!state.routes.size) {
      const row = document.createElement('tr'); const cell = document.createElement('td');
      cell.colSpan = 4; cell.className = 'empty-state'; cell.textContent = 'No active routes.'; row.append(cell); elements.routeRows.append(row);
    }
    renderDispatchQueue(); updateMetrics();
  } catch (error) {
    setMessage(error instanceof Error ? error.message : 'Could not load operations data.', true);
  }
}

function replaceSnapshot(snapshot) {
  const liveDrivers = new Map((snapshot.drivers || []).map((driver) => [driver.driver_id, driver]));
  const liveRoutes = new Map((snapshot.routes || []).map((route) => [route.route_id, route]));
  state.drivers.clear(); state.routes.clear(); state.driverRows.clear(); state.routeRows.clear();
  state.driverMarkers.forEach((marker) => state.map?.removeLayer(marker)); state.driverMarkers.clear();
  state.stopLayer?.clearLayers();
  state.selectedRouteId = null; elements.routeDetail.hidden = true;
  elements.driverRows.replaceChildren(); elements.routeRows.replaceChildren();
  for (const [driverId, durable] of state.durableDrivers) {
    const driver = { ...durable, ...(liveDrivers.get(driverId) || {}) };
    state.drivers.set(driverId, driver); updateDriverRow(driver);
  }
  for (const [driverId, driver] of liveDrivers) {
    if (!state.drivers.has(driverId)) { state.drivers.set(driverId, driver); updateDriverRow(driver); }
  }
  for (const routeId of new Set([...state.durableRoutes.keys(), ...liveRoutes.keys()])) {
    const route = mergeRouteData(state.durableRoutes.get(routeId), liveRoutes.get(routeId));
    state.routes.set(routeId, route); updateRouteRow(route);
  }
  if (!state.drivers.size) {
    const empty = document.createElement('tr'); const cell = document.createElement('td');
    cell.colSpan = 5; cell.className = 'empty-state'; cell.textContent = 'No active driver roster entries.'; empty.append(cell); elements.driverRows.append(empty);
  }
  if (!state.routes.size) {
    const empty = document.createElement('tr'); const cell = document.createElement('td');
    cell.colSpan = 4; cell.className = 'empty-state'; cell.textContent = 'No active routes.'; empty.append(cell); elements.routeRows.append(empty);
  }
  if (state.map && !state.hasCentered) state.map.setView([20.5937, 78.9629], 5);
  renderDispatchQueue(); updateMetrics(); setMessage(`Live snapshot received at ${new Date(snapshot.server_time).toLocaleTimeString()}.`);
}

function applyMessage(message) {
  state.lastUpdateAt = Date.now();
  if (message.type === 'snapshot') { replaceSnapshot(message); return; }
  if (message.type === 'driver.updated') {
    const previous = state.drivers.get(message.driver_id) || { driver_id: message.driver_id, stale: false };
    const driver = { ...previous, ...message };
    state.drivers.set(driver.driver_id, driver); updateDriverRow(driver);
    if (message.current_route_id && message.route_status) {
      const route = state.routes.get(message.current_route_id);
      if (route) { route.status = message.route_status; updateRouteRow(route); }
    }
    updateMetrics(); return;
  }
  if (message.type === 'driver.stale' || message.type === 'driver.recovered') {
    const driver = state.drivers.get(message.driver_id);
    if (driver) { driver.stale = message.type === 'driver.stale'; updateDriverRow(driver); updateMetrics(); }
    return;
  }
  if (message.type === 'route.upserted') {
    const previous = state.routes.get(message.route_id) || {};
    const route = { ...previous, ...message };
    state.routes.set(route.route_id, route); updateRouteRow(route); updateMetrics();
    if (state.selectedRouteId === route.route_id) renderRouteStops(route);
    return;
  }
  if (message.type === 'route.progress') {
    const route = state.routes.get(message.route_id);
    if (route) { Object.assign(route, message); updateRouteRow(route); updateMetrics(); }
    return;
  }
  if (message.type === 'route.completed') {
    const route = state.routes.get(message.route_id);
    if (route) {
      Object.assign(route, message, { status: 'completed' });
      const driver = state.drivers.get(route.driver_id);
      if (driver && driver.current_route_id === route.route_id) {
        driver.current_route_id = null; driver.status = 'idle'; updateDriverRow(driver);
      }
      state.routes.delete(route.route_id); state.routeRows.get(route.route_id)?.row.remove(); state.routeRows.delete(route.route_id);
      if (state.selectedRouteId === route.route_id) { state.selectedRouteId = null; state.stopLayer?.clearLayers(); elements.routeDetail.hidden = true; }
      updateMetrics();
    }
    return;
  }
  if (message.type === 'rescue.requested') {
    const route = state.routes.get(message.route_id);
    if (route) { route.rescue_pending = true; updateRouteRow(route); updateMetrics(); }
  }
}

function flushMessages() {
  state.frameRequested = false;
  const messages = state.pendingMessages.splice(0);
  for (const message of messages) applyMessage(message);
}

function queueMessage(message) {
  state.pendingMessages.push(message);
  if (!state.frameRequested) {
    state.frameRequested = true;
    requestAnimationFrame(flushMessages);
  }
}

async function refreshSession() {
  try {
    const response = await fetch('/auth/refresh', { method: 'POST', headers: { Accept: 'application/json' }, credentials: 'same-origin' });
    if (response.status === 401) {
      window.location.assign('/login?next=%2Ffleet-manager');
      return false;
    }
    return response.ok ? true : null;
  } catch {
    return null;
  }
}

function connect() {
  setConnection('Connecting', 'connecting');
  let socket;
  try { socket = new WebSocket(mapWebSocketUrl()); }
  catch { scheduleReconnect(); return; }
  state.socket = socket;
  socket.addEventListener('open', () => {
    state.reconnectDelay = 1000;
    setConnection('Live', 'live');
    state.heartbeat = window.setInterval(() => {
      if (socket.readyState === WebSocket.OPEN) socket.send('ping');
    }, 20000);
  });
  socket.addEventListener('message', (event) => {
    try { queueMessage(JSON.parse(event.data)); }
    catch { setMessage('Received an invalid live update.', true); }
  });
  socket.addEventListener('error', () => setConnection('Reconnecting', 'offline'));
  socket.addEventListener('close', async (event) => {
    window.clearInterval(state.heartbeat);
    setConnection('Reconnecting', 'offline');
    if (event.code === 4401 || event.code === 1006) {
      const refreshed = await refreshSession();
      if (refreshed === false) return;
    }
    scheduleReconnect();
  });
}

function scheduleReconnect() {
  window.clearTimeout(state.reconnectTimer);
  setConnection('Reconnecting', 'offline');
  const jitter = Math.random() * Math.min(1000, state.reconnectDelay * 0.2);
  state.reconnectTimer = window.setTimeout(connect, state.reconnectDelay + jitter);
  state.reconnectDelay = Math.min(state.reconnectDelay * 2, 30000);
}

document.querySelector('#sign-out').addEventListener('click', async () => {
  try { await fetch('/auth/logout', { method: 'POST', credentials: 'same-origin' }); }
  finally { window.location.assign('/login'); }
});
elements.search.addEventListener('input', () => state.drivers.forEach(updateDriverRow));
elements.filter.addEventListener('change', () => state.drivers.forEach(updateDriverRow));
elements.warehouseFilter.addEventListener('change', renderDispatchQueue);
window.setInterval(() => {
  if (!state.lastUpdateAt) { elements.lastUpdate.textContent = '—'; return; }
  const ageSeconds = Math.max(0, Math.floor((Date.now() - state.lastUpdateAt) / 1000));
  elements.lastUpdate.textContent = ageSeconds < 2 ? 'just now' : `${ageSeconds}s ago`;
}, 1000);

initializeMap();
connect();
refreshOperationalSnapshot();
window.setInterval(refreshOperationalSnapshot, 60000);
