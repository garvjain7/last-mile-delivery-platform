const elements = {
  age: document.querySelector('#snapshot-age'), warehouse: document.querySelector('#warehouse-select'),
  start: document.querySelector('#shift-start'), end: document.querySelector('#shift-end'),
  orderSearch: document.querySelector('#order-search'), orders: document.querySelector('#orders-list'),
  vehicles: document.querySelector('#vehicles-list'), orderHelp: document.querySelector('#order-help'),
  vehicleHelp: document.querySelector('#vehicle-help'), count: document.querySelector('#pending-count'),
  summary: document.querySelector('#selection-summary'), feedback: document.querySelector('#feedback'),
  optimize: document.querySelector('#optimize'), routes: document.querySelector('#route-rows'),
};
const state = { snapshot: null, selectedOrders: new Set(), selectedVehicles: new Set(), loading: false, submitting: false, pendingDispatchEventId: null, dispatchTimeout: null, rescuePending: new Map(), canRequestRescue: false, socket: null, reconnectDelay: 1000, reconnectTimer: null, heartbeat: null };

function escapeHtml(value) {
  return String(value ?? '').replace(/[&<>"']/g, (char) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[char]);
}

function formatLoad(order) {
  return `${Number(order.weight_kg).toLocaleString(undefined, { maximumFractionDigits: 2 })} kg · ${Number(order.volume_m3).toLocaleString(undefined, { maximumFractionDigits: 3 })} m³`;
}

function currentWarehouse() {
  return state.snapshot?.warehouses?.find((warehouse) => warehouse.warehouse_id === elements.warehouse.value);
}

function visibleOrders() {
  const warehouseId = elements.warehouse.value;
  const query = elements.orderSearch.value.trim().toLowerCase();
  return (state.snapshot?.dispatch_queue || []).filter((order) => {
    if (order.status !== 'pending' || order.warehouse_id !== warehouseId) return false;
    const haystack = `${order.merchant_order_ref || ''} ${order.merchant_name || ''} ${order.order_id}`.toLowerCase();
    return !query || haystack.includes(query);
  });
}

function eligibleVehicles() {
  return (state.snapshot?.drivers || []).filter((driver) => driver.availability_status === 'available'
    && driver.vehicle?.is_active && driver.vehicle?.vehicle_id);
}

function renderWarehouses() {
  const warehouses = (state.snapshot?.warehouses || []).filter((warehouse) => warehouse.is_active);
  const previous = elements.warehouse.value;
  elements.warehouse.innerHTML = '<option value="">Choose warehouse</option>' + warehouses.map((warehouse) =>
    `<option value="${escapeHtml(warehouse.warehouse_id)}">${escapeHtml(warehouse.code)} · ${escapeHtml(warehouse.name)}</option>`).join('');
  if (warehouses.some((warehouse) => warehouse.warehouse_id === previous)) elements.warehouse.value = previous;
  else if (warehouses.length === 1) elements.warehouse.value = warehouses[0].warehouse_id;
}

function renderOrders() {
  const orders = visibleOrders();
  const visibleIds = new Set(orders.map((order) => order.order_id));
  for (const id of state.selectedOrders) if (!visibleIds.has(id)) state.selectedOrders.delete(id);
  elements.orderHelp.textContent = `${orders.length} pending order${orders.length === 1 ? '' : 's'} at this warehouse.`;
  elements.orders.innerHTML = orders.length ? orders.map((order) => {
    const id = escapeHtml(order.order_id);
    const reference = order.merchant_order_ref || order.order_id.slice(0, 8);
    const windowText = order.window_earliest && order.window_latest
      ? `${new Date(order.window_earliest).toLocaleString()} – ${new Date(order.window_latest).toLocaleTimeString()}`
      : 'No delivery window';
    return `<label class="choice-row"><input type="checkbox" data-order-id="${id}" ${state.selectedOrders.has(order.order_id) ? 'checked' : ''}><span><strong>${escapeHtml(reference)}</strong><small>${escapeHtml(order.merchant_name)} · ${escapeHtml(windowText)}</small></span><span class="choice-facts"><b>${escapeHtml(formatLoad(order))}</b><small>${escapeHtml(order.status)}</small></span></label>`;
  }).join('') : '<p class="empty-state">No pending orders are available for this warehouse.</p>';
  elements.orders.querySelectorAll('[data-order-id]').forEach((checkbox) => checkbox.addEventListener('change', () => {
    if (checkbox.checked && state.selectedOrders.size >= 100) {
      setFeedback('A single optimization batch is limited to 100 orders.', 'error');
      checkbox.checked = false; return;
    }
    checkbox.checked ? state.selectedOrders.add(checkbox.dataset.orderId) : state.selectedOrders.delete(checkbox.dataset.orderId);
    renderOrders(); updateSelection();
  }));
}

function renderVehicles() {
  const vehicles = eligibleVehicles();
  const selectable = new Set(vehicles.map((driver) => driver.vehicle.vehicle_id));
  for (const id of state.selectedVehicles) if (!selectable.has(id)) state.selectedVehicles.delete(id);
  elements.vehicleHelp.textContent = `${vehicles.length} active vehicle${vehicles.length === 1 ? '' : 's'} with an available driver.`;
  elements.vehicles.innerHTML = vehicles.length ? vehicles.map((driver) => {
    const vehicle = driver.vehicle;
    const vehicleId = escapeHtml(vehicle.vehicle_id);
    return `<label class="choice-row"><input type="checkbox" data-vehicle-id="${vehicleId}" ${state.selectedVehicles.has(vehicle.vehicle_id) ? 'checked' : ''}><span><strong>${escapeHtml(driver.driver_name)}</strong><small>${escapeHtml(vehicle.registration_number)} · ${escapeHtml(vehicle.type.replaceAll('_', ' '))}</small></span><span class="choice-facts"><b>${Number(vehicle.max_weight_kg).toLocaleString()} kg</b><small>${Number(vehicle.max_volume_m3).toLocaleString()} m³</small></span></label>`;
  }).join('') : '<p class="empty-state">No active vehicles with available drivers.</p>';
  elements.vehicles.querySelectorAll('[data-vehicle-id]').forEach((checkbox) => checkbox.addEventListener('change', () => {
    if (checkbox.checked && state.selectedVehicles.size >= 20) {
      setFeedback('A single optimization batch is limited to 20 vehicles.', 'error');
      checkbox.checked = false; return;
    }
    checkbox.checked ? state.selectedVehicles.add(checkbox.dataset.vehicleId) : state.selectedVehicles.delete(checkbox.dataset.vehicleId);
    renderVehicles(); updateSelection();
  }));
}

function renderRoutes() {
  const routes = state.snapshot?.routes || [];
  elements.routes.innerHTML = routes.length ? routes.map((route) => `<tr>
    <td>${escapeHtml(route.warehouse_code || '—')}</td><td>${escapeHtml(route.driver_name)}</td>
    <td>${escapeHtml(route.vehicle_registration)}</td>
    <td><div class="route-stops">${route.stops.map((stop) => `${stop.sequence}. ${escapeHtml(stop.merchant_order_ref || stop.order_id.slice(0, 8))}`).join('<br>')}</div></td>
    <td>${route.total_distance_m == null ? '—' : `${(route.total_distance_m / 1000).toFixed(1)} km`}</td>
    <td class="route-status">${escapeHtml(route.status.replaceAll('_', ' '))}${state.rescuePending.has(route.route_id) ? ' · rescue requested' : ''}</td>
    <td>${state.canRequestRescue && !state.rescuePending.has(route.route_id) ? `<button class="route-rescue" type="button" data-route-rescue="${escapeHtml(route.route_id)}">Request rescue</button>` : '—'}</td></tr>`).join('')
    : '<tr><td colspan="7" class="empty-state">No active routes.</td></tr>';
  elements.routes.querySelectorAll('[data-route-rescue]').forEach((button) => button.addEventListener('click', () => requestRescue(button.dataset.routeRescue, button)));
}

function updateSelection() {
  const warehouse = currentWarehouse();
  const orders = visibleOrders().filter((order) => state.selectedOrders.has(order.order_id));
  const vehicles = eligibleVehicles().filter((driver) => state.selectedVehicles.has(driver.vehicle.vehicle_id));
  const totalWeight = orders.reduce((sum, order) => sum + Number(order.weight_kg), 0);
  const totalVolume = orders.reduce((sum, order) => sum + Number(order.volume_m3), 0);
  elements.summary.textContent = `${orders.length} order${orders.length === 1 ? '' : 's'} · ${vehicles.length} vehicle${vehicles.length === 1 ? '' : 's'} · ${totalWeight.toFixed(1)} kg · ${totalVolume.toFixed(3)} m³`;
  elements.count.textContent = String((state.snapshot?.dispatch_queue || []).filter((order) => order.status === 'pending').length);
  elements.optimize.disabled = state.loading || state.submitting || Boolean(state.pendingDispatchEventId) || !warehouse || orders.length === 0 || vehicles.length === 0;
}

async function refreshSnapshot({ preserveFeedback = true } = {}) {
  if (state.loading) return;
  state.loading = true;
  updateSelection();
  try {
    const response = await fetch('/api/control-tower/snapshot', { credentials: 'same-origin', headers: { Accept: 'application/json' }, cache: 'no-store' });
    if (response.status === 401) { window.location.assign('/login?next=%2Fdispatcher'); return; }
    if (!response.ok) throw new Error(response.status === 403 ? 'Your account is not assigned to an operations warehouse.' : 'Could not load operations data.');
    state.snapshot = await response.json();
    state.canRequestRescue = state.snapshot.capabilities?.can_request_rescue === true;
    elements.age.textContent = `Updated ${new Date(state.snapshot.generated_at).toLocaleTimeString()}`;
    renderWarehouses(); renderOrders(); renderVehicles(); renderRoutes(); updateSelection();
    if (!preserveFeedback) setFeedback('Operations data refreshed.', 'ok');
  } catch (error) {
    setFeedback(error.message || 'Operations data is unavailable.', 'error');
    elements.age.textContent = 'Snapshot unavailable';
  } finally { state.loading = false; updateSelection(); }
}

async function requestRescue(routeId, button) {
  button.disabled = true;
  setFeedback('Sending rescue request to Control Tower…');
  try {
    const response = await fetch(`/api/control-tower/rescue/${encodeURIComponent(routeId)}`, {
      method: 'POST', credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json', Accept: 'application/json' },
      body: JSON.stringify({ shift_end: new Date(elements.end.value).toISOString() }),
    });
    const result = await response.json().catch(() => ({}));
    if (response.status === 401) { window.location.assign('/login?next=%2Fdispatcher'); return; }
    if (!response.ok) throw new Error(result.detail || 'Route rescue request was rejected.');
    const route = (state.snapshot?.routes || []).find((item) => item.route_id === routeId);
    state.rescuePending.set(routeId, Number(route?.version) || 0);
    setFeedback('Rescue request accepted by Control Tower. A new route version will appear after the routing worker completes replanning.', 'ok');
    renderRoutes();
  } catch (error) {
    setFeedback(error.message || 'Control Tower rescue is unavailable.', 'error');
    button.disabled = false;
  }
}

function setFeedback(message, kind = '') {
  elements.feedback.textContent = message;
  elements.feedback.className = kind === 'error' ? 'feedback-error' : kind === 'ok' ? 'feedback-ok' : '';
}

function localDateTime(date) {
  const offset = date.getTimezoneOffset() * 60_000;
  return new Date(date.getTime() - offset).toISOString().slice(0, 16);
}

async function optimize() {
  const warehouse = currentWarehouse();
  const start = new Date(elements.start.value);
  const end = new Date(elements.end.value);
  if (!warehouse || !Number.isFinite(start.getTime()) || !Number.isFinite(end.getTime()) || end <= start) {
    setFeedback('Choose a warehouse and a valid shift window.', 'error'); return;
  }
  state.submitting = true; updateSelection();
  setFeedback('Checking availability and sending this batch to the routing worker…');
  try {
    const response = await fetch('/api/control-tower/dispatch/optimize', {
      method: 'POST', credentials: 'same-origin', headers: { 'Content-Type': 'application/json', Accept: 'application/json' },
      body: JSON.stringify({
        warehouse_id: warehouse.warehouse_id,
        order_ids: [...state.selectedOrders], vehicle_ids: [...state.selectedVehicles],
        shift_start: start.toISOString(), shift_end: end.toISOString(),
      }),
    });
    const result = await response.json().catch(() => ({}));
    if (response.status === 401) { window.location.assign('/login?next=%2Fdispatcher'); return; }
    if (!response.ok) throw new Error(result.detail?.detail || result.detail || 'The dispatch request was rejected. Refresh data and try again.');
    state.selectedOrders.clear(); state.selectedVehicles.clear();
    state.pendingDispatchEventId = result.event_id;
    window.clearTimeout(state.dispatchTimeout);
    state.dispatchTimeout = window.setTimeout(() => {
      state.pendingDispatchEventId = null;
      setFeedback('No optimizer result arrived within 60 seconds. Refresh the queue before retrying this batch.', 'error');
      refreshSnapshot();
    }, 60_000);
    setFeedback(`Dispatch request ${result.event_id} accepted. Routes will appear after VROOM optimization and database persistence.`, 'ok');
    await refreshSnapshot();
    window.setTimeout(() => refreshSnapshot(), 5000);
  } catch (error) { setFeedback(error.message || 'Could not submit dispatch request.', 'error'); }
  finally { state.submitting = false; renderOrders(); renderVehicles(); updateSelection(); }
}

async function refreshLogin() {
  try {
    const response = await fetch('/auth/refresh', { method: 'POST', credentials: 'same-origin', headers: { Accept: 'application/json' } });
    if (response.status === 401) { window.location.assign('/login?next=%2Fdispatcher'); return false; }
    return response.ok;
  } catch { return null; }
}

function connectLive() {
  const url = new URL('/api/control-tower/ws/fleet', window.location.href);
  url.protocol = url.protocol === 'https:' ? 'wss:' : 'ws:';
  const socket = new WebSocket(url);
  state.socket = socket;
  socket.addEventListener('open', () => {
    state.reconnectDelay = 1000;
    state.heartbeat = window.setInterval(() => { if (socket.readyState === WebSocket.OPEN) socket.send('ping'); }, 20000);
  });
  socket.addEventListener('message', (message) => {
    try {
      const event = JSON.parse(message.data);
      if (event.type === 'rescue.requested') {
        const route = (state.snapshot?.routes || []).find((item) => item.route_id === event.route_id);
        state.rescuePending.set(event.route_id, Number(route?.version) || 0); renderRoutes(); return;
      }
      if (event.type === 'rescue.failed') {
        state.rescuePending.delete(event.route_id);
        setFeedback(`Route rescue failed: ${event.reason}`, 'error'); renderRoutes(); return;
      }
      if (event.type === 'route.upserted') {
        const requestedVersion = state.rescuePending.get(event.route_id);
        if (requestedVersion !== undefined && Number(event.version) > requestedVersion) state.rescuePending.delete(event.route_id);
        refreshSnapshot(); return;
      }
      if (event.type !== 'dispatch.completed' || event.request_event_id !== state.pendingDispatchEventId) return;
      state.pendingDispatchEventId = null;
      window.clearTimeout(state.dispatchTimeout);
      if (event.rejection_reason) setFeedback(`Dispatch was rejected: ${event.rejection_reason}`, 'error');
      else if (event.unassigned_order_ids.length) setFeedback(`${event.assigned_order_ids.length} order(s) assigned across ${event.route_ids.length} route(s); ${event.unassigned_order_ids.length} remain pending because no feasible vehicle capacity/route was found.`, 'ok');
      else setFeedback(`${event.assigned_order_ids.length} order(s) assigned across ${event.route_ids.length} route(s).`, 'ok');
      refreshSnapshot();
    } catch { /* Ignore unrelated or malformed live updates; polling remains available. */ }
  });
  socket.addEventListener('close', async (event) => {
    window.clearInterval(state.heartbeat);
    if (event.code === 4401) { const refreshed = await refreshLogin(); if (refreshed === false) return; }
    window.clearTimeout(state.reconnectTimer);
    const jitter = Math.random() * Math.min(1000, state.reconnectDelay * 0.2);
    state.reconnectTimer = window.setTimeout(connectLive, state.reconnectDelay + jitter);
    state.reconnectDelay = Math.min(state.reconnectDelay * 2, 30000);
  });
}

function setDefaultShift() {
  const now = new Date();
  const start = new Date(now); start.setMinutes(Math.ceil(start.getMinutes() / 15) * 15, 0, 0);
  const end = new Date(start); end.setHours(end.getHours() + 8);
  elements.start.value = localDateTime(start); elements.end.value = localDateTime(end);
}

elements.warehouse.addEventListener('change', () => { state.selectedOrders.clear(); renderOrders(); updateSelection(); });
elements.orderSearch.addEventListener('input', () => { renderOrders(); updateSelection(); });
document.querySelector('#select-visible').addEventListener('click', () => {
  visibleOrders().slice(0, 100).forEach((order) => state.selectedOrders.add(order.order_id)); renderOrders(); updateSelection();
  if (visibleOrders().length > 100) setFeedback('A single optimization batch is limited to 100 orders.', 'error');
});
document.querySelector('#refresh').addEventListener('click', () => refreshSnapshot({ preserveFeedback: false }));
document.querySelector('#optimize').addEventListener('click', optimize);
document.querySelector('#sign-out').addEventListener('click', async () => {
  try { await fetch('/auth/logout', { method: 'POST', credentials: 'same-origin' }); }
  finally { window.location.assign('/login'); }
});
setDefaultShift();
refreshSnapshot();
connectLive();
window.setInterval(() => refreshSnapshot(), 15_000);
