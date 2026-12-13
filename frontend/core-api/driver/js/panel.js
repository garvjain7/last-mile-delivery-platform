const $ = (selector, root = document) => root.querySelector(selector);
const state = { dashboard: null, activeRoute: null, history: [], historyHasMore: false, currentTab: 'overview', selectedOrder: null, gpsWatch: null, lastGpsAt: 0 };
let outboxDatabase;

function openOutbox() {
  if (outboxDatabase) return outboxDatabase;
  outboxDatabase = new Promise((resolve, reject) => {
    const opening = indexedDB.open('lastmile-driver-outbox', 1);
    opening.onupgradeneeded = () => {
      if (!opening.result.objectStoreNames.contains('events')) opening.result.createObjectStore('events', { keyPath: 'event_id' });
    };
    opening.onsuccess = () => resolve(opening.result);
    opening.onerror = () => reject(opening.error || new Error('Offline event storage is unavailable.'));
  });
  return outboxDatabase;
}

async function outboxRequest(mode, action, value) {
  const database = await openOutbox();
  return new Promise((resolve, reject) => {
    const transaction = database.transaction('events', mode);
    const store = transaction.objectStore('events');
    const request = action === 'all' ? store.getAll() : action === 'delete' ? store.delete(value) : store.put(value);
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => reject(request.error || new Error('Could not save driver event locally.'));
    transaction.onerror = () => reject(transaction.error || new Error('Could not save driver event locally.'));
  });
}

async function queueDriverEvent(body) {
  const items = await outboxRequest('readonly', 'all');
  if (body.event_type === 'driver.location.updated') {
    for (const item of items) {
      if (!item.submitted && item.body.event_type === 'driver.location.updated') {
        await outboxRequest('readwrite', 'delete', item.event_id);
      }
    }
  } else if (items.length >= 500) {
    throw new Error('The offline event queue is full. Reconnect before recording another delivery action.');
  }
  const item = { event_id: body.event_id, created_at: Date.now(), body, submitted: false };
  await outboxRequest('readwrite', 'put', item);
  return item;
}

async function api(path, options = {}) {
  const headers = new Headers(options.headers || {});
  if (options.body && !(options.body instanceof FormData)) headers.set('Content-Type', 'application/json');
  const response = await fetch(`/driver${path}`, { ...options, headers, credentials: 'same-origin', cache: 'no-store' });
  const isJson = (response.headers.get('content-type') || '').includes('application/json');
  const body = isJson ? await response.json() : await response.text();
  if (!response.ok) {
    if (response.status === 401) location.assign(`/login?next=${encodeURIComponent('/driver')}`);
    const detail = typeof body === 'object' ? body.detail : body;
    throw new Error(typeof detail === 'string' ? detail : 'Request failed.');
  }
  return body;
}

const el = (tag, text, className) => {
  const item = document.createElement(tag);
  if (text !== undefined && text !== null) item.textContent = text;
  if (className) item.className = className;
  return item;
};
const fmtDate = (value) => value ? new Date(value).toLocaleString([], { dateStyle: 'medium', timeStyle: 'short' }) : '—';
const fmtDistance = (value) => value == null ? '—' : value >= 1000 ? `${(value / 1000).toFixed(1)} km` : `${value} m`;

function showMessage(text, type = 'info') {
  const box = $('#global-message'); box.hidden = !text; box.className = `message ${type}`; box.textContent = text || '';
}
function statusPill(value) {
  const labels = { planned: 'Ready to start', in_progress: 'On route', completed: 'Completed', cancelled: 'Cancelled', pending: 'Pending', delivered: 'Delivered', failed: 'Delivery issue' };
  return el('span', labels[value] || String(value || '').replaceAll('_', ' '), `pill ${value || ''}`);
}
function button(label, kind, callback) {
  const item = el('button', label, `button ${kind || ''}`); item.type = 'button'; item.addEventListener('click', callback); return item;
}
function card(title, subtitle = '') {
  const item = el('section', undefined, 'card');
  const head = el('div', undefined, 'card-head');
  const copy = el('div'); copy.append(el('h2', title), el('p', subtitle, 'muted'));
  head.append(copy); item.append(head); return item;
}
function routeMapUrl(route) {
  const stops = route.stops.filter((stop) => stop.latitude != null && stop.longitude != null);
  if (!stops.length) return null;
  const query = new URLSearchParams({ api: '1', origin: `${route.warehouse.latitude},${route.warehouse.longitude}`, destination: `${stops.at(-1).latitude},${stops.at(-1).longitude}` });
  if (stops.length > 1) query.set('waypoints', stops.slice(0, -1).map((stop) => `${stop.latitude},${stop.longitude}`).join('|'));
  return `https://www.google.com/maps/dir/?${query}`;
}
function stopMapUrl(stop) {
  const destination = stop.latitude == null ? stop.delivery_address : `${stop.latitude},${stop.longitude}`;
  return `https://www.google.com/maps/dir/?api=1&destination=${encodeURIComponent(destination)}`;
}

function renderOverview() {
  const root = $('#view-overview'); root.replaceChildren();
  if (!state.dashboard) return;
  const { driver, stats, active_routes: routes, history } = state.dashboard;
  $('#welcome-title').textContent = `Good day, ${driver.full_name.split(' ')[0]}.`;
  $('#welcome-subtitle').textContent = driver.status === 'pending' ? 'Your driver account is awaiting operations approval.' : 'Your routes and delivery progress are up to date.';
  const availabilityButton = $('#availability-button');
  availabilityButton.hidden = !['available', 'offline'].includes(driver.status);
  availabilityButton.textContent = driver.status === 'available' ? 'Go offline' : 'Go available';
  availabilityButton.disabled = Boolean(routes.length);
  const statsGrid = el('div', undefined, 'stats-grid');
  for (const [label, value] of [['Active routes', stats.active_routes], ['Delivered', stats.completed_deliveries], ['Delivery issues', stats.failed_deliveries], ['Driver status', driver.status]]) {
    const stat = el('article', undefined, 'stat-card'); stat.append(el('span', label, 'muted'), el('strong', String(value).replaceAll('_', ' '))); statsGrid.append(stat);
  }
  root.append(statsGrid);
  if (driver.status === 'pending') {
    const approval = card('Account review', 'Operations must approve your driver profile before dispatch.');
    approval.append(el('p', 'You can add your vehicle information while your profile is under review.', 'callout')); root.append(approval);
  }
  const route = routes[0];
  if (route) {
    const active = card(route.status === 'planned' ? 'Assigned route' : 'Route in progress', `${route.warehouse.name} · ${route.stops.length} delivery stops`);
    const summary = el('div', undefined, 'route-summary');
    summary.append(statusPill(route.status), el('span', fmtDistance(route.total_distance_m), 'summary-chip'), el('span', route.vehicle?.registration_number || 'Vehicle not assigned', 'summary-chip'));
    active.append(summary);
    const next = route.stops.find((stop) => stop.status === 'pending');
    active.append(el('p', next ? `Next: ${next.sequence}. ${next.recipient_name} · ${next.delivery_address}` : 'All route stops are complete.', 'next-stop'));
    active.append(button('Open route', 'primary', () => showTab('route'))); root.append(active);
  } else {
    const empty = card('No active route', driver.status === 'available' ? 'A dispatcher will assign your next route here.' : 'Routes appear here when your profile and dispatch are ready.');
    if (!driver.vehicle) empty.append(button('Add vehicle details', 'primary', () => showTab('vehicle')));
    root.append(empty);
  }
  const recent = card('Recent history', 'Latest completed or cancelled routes.');
  if (!history.length) recent.append(el('p', 'Completed deliveries will appear here.', 'empty-state'));
  for (const routeRow of history.slice(0, 3)) {
    const row = el('div', undefined, 'history-row'); const left = el('div');
    left.append(el('strong', routeRow.warehouse.name), el('span', `${routeRow.stops.length} stops · ${fmtDate(routeRow.completed_at || routeRow.started_at)}`, 'muted'));
    row.append(left, statusPill(routeRow.status)); recent.append(row);
  }
  root.append(recent);
}

function renderStop(route, stop, firstPendingSequence) {
  const item = el('article', undefined, `stop-card ${stop.status}`);
  const top = el('div', undefined, 'stop-top');
  top.append(el('span', String(stop.sequence).padStart(2, '0'), 'sequence'));
  const title = el('div'); title.append(el('strong', stop.recipient_name), el('span', stop.delivery_address, 'muted address'));
  top.append(title, statusPill(stop.status)); item.append(top);
  const details = el('div', undefined, 'stop-details'); details.append(el('span', `${stop.weight_kg} kg`), el('span', `ETA ${fmtDate(stop.planned_arrival_at)}`)); item.append(details);
  const actions = el('div', undefined, 'stop-actions');
  const call = el('a', 'Call customer', 'button secondary small'); call.href = `tel:${stop.recipient_phone}`;
  const maps = el('a', 'Navigate', 'button secondary small'); maps.href = stopMapUrl(stop); maps.target = '_blank'; maps.rel = 'noopener noreferrer';
  actions.append(call, maps, button('Order details', 'quiet small', () => openStop(route, stop))); item.append(actions);
  if (stop.status === 'pending' && route.status === 'in_progress' && firstPendingSequence === stop.sequence) item.append(button('Work this delivery', 'primary small', () => openStop(route, stop)));
  return item;
}

function renderRoute() {
  const root = $('#view-route'); root.replaceChildren();
  const route = state.activeRoute;
  if (!route) { root.append(card('No active route', 'Your assigned warehouse pickup and delivery sequence will appear here.')); return; }
  const section = card(`Route ${route.route_id.slice(0, 8)}`, `${route.warehouse.name} · ${route.stops.length} stops`);
  const meta = el('div', undefined, 'route-summary');
  meta.append(statusPill(route.status), el('span', fmtDistance(route.total_distance_m), 'summary-chip'), el('span', `${Math.round((route.total_duration_s || 0) / 60)} min planned`, 'summary-chip'));
  section.append(meta);
  const fullMap = routeMapUrl(route);
  if (fullMap) { const link = el('a', 'Open full route in Google Maps ↗', 'button secondary'); link.href = fullMap; link.target = '_blank'; link.rel = 'noopener noreferrer'; section.append(link); }
  const pickup = el('div', undefined, 'pickup-card'); pickup.append(el('span', 'WAREHOUSE PICKUP', 'eyebrow'), el('strong', route.warehouse.name), el('span', route.warehouse.address, 'muted')); section.append(pickup);
  if (route.status === 'planned') {
    section.append(el('p', 'Review the route and assigned vehicle, then start your shift.', 'callout'));
    section.append(button('Start route', 'primary', () => startRoute(route)));
  } else if (!route.pickup_confirmed) {
    section.append(el('p', 'Confirm that every parcel in this route manifest was collected from the warehouse.', 'callout'));
    section.append(button('Confirm warehouse pickup', 'primary', () => confirmPickup(route)));
  } else section.append(el('p', 'Pickup recorded. Deliver the stops in the optimized sequence below.', 'success-callout'));
  const stops = el('div', undefined, 'stops-list');
  const first = route.stops.find((stop) => stop.status === 'pending')?.sequence;
  for (const stop of route.stops) stops.append(renderStop(route, stop, first ?? null));
  section.append(stops); root.append(section);
}

async function openStop(route, stop) {
  state.selectedOrder = stop.order_id;
  const root = $('#view-route'); root.replaceChildren();
  const section = card(`Stop ${stop.sequence} · ${stop.recipient_name}`, stop.delivery_address); section.append(statusPill(stop.status));
  const fields = el('dl', undefined, 'order-fields');
  for (const [label, value] of [['Customer', stop.recipient_name], ['Phone', stop.recipient_phone], ['Address', stop.delivery_address], ['Tracking ID', stop.tracking_token], ['Weight', `${stop.weight_kg} kg`], ['Volume', `${stop.volume_m3} m³`], ['Delivery window', stop.window_earliest ? `${fmtDate(stop.window_earliest)} – ${fmtDate(stop.window_latest)}` : 'No time window'], ['Planned arrival', fmtDate(stop.planned_arrival_at)]]) {
    const row = el('div'); row.append(el('dt', label), el('dd', value || '—')); fields.append(row);
  }
  section.append(fields);
  const actions = el('div', undefined, 'stop-actions'); const call = el('a', 'Call customer', 'button secondary'); call.href = `tel:${stop.recipient_phone}`;
  const maps = el('a', 'Navigate to address', 'button secondary'); maps.href = stopMapUrl(stop); maps.target = '_blank'; maps.rel = 'noopener noreferrer'; actions.append(call, maps); section.append(actions);
  if (stop.status === 'pending' && route.status === 'in_progress') {
    const arrival = button(stop.arrived_at ? 'Arrival recorded' : 'I have arrived', 'secondary', () => recordArrival(route, stop)); arrival.disabled = Boolean(stop.arrived_at); section.append(arrival);
    const delivery = card('Confirm with customer', 'Ask the customer for the six-digit code shown in their order details.');
    const proof = await api(`/routes/${route.route_id}/stops/${stop.order_id}/proof`);
    if (proof.otp_verified) {
      delivery.append(el('p', 'Customer code verified.', 'success-callout'));
      await renderProofControls(delivery, route, stop, proof);
    } else {
      const form = el('form', undefined, 'inline-form'); const input = document.createElement('input');
      input.inputMode = 'numeric'; input.autocomplete = 'one-time-code'; input.pattern = '[0-9]{6}'; input.maxLength = 6; input.required = true; input.placeholder = '6-digit code'; input.setAttribute('aria-label', 'Customer delivery code');
      const submit = el('button', 'Verify code', 'button primary'); submit.type = 'submit'; const feedback = el('p', '', 'form-feedback');
      form.append(input, submit); form.addEventListener('submit', async (event) => {
        event.preventDefault(); submit.disabled = true; feedback.textContent = 'Checking code…';
        try {
          await api(`/routes/${route.route_id}/stops/${stop.order_id}/verify-otp`, { method: 'POST', body: JSON.stringify({ code: input.value.trim() }) });
          const receipt = await sendEvent({ event_type: 'delivery.otp_verified', route_id: route.route_id, order_id: stop.order_id });
          await waitForEvent(receipt.event_id); await openStop(route, stop);
        } catch (error) { feedback.textContent = error.message; submit.disabled = false; }
      }); delivery.append(form, feedback);
    }
    section.append(delivery);
  }
  section.append(button('Back to route', 'quiet', renderRoute)); root.append(section);
}

async function renderProofControls(root, route, stop, proof) {
  root.append(el('p', `${proof.photo_count} of 2 required photos saved.`, 'muted'));
  if (proof.photo_count < 2) {
    const form = el('form', undefined, 'upload-form'); const label = el('label', 'Add at least two photos of the delivered parcel', 'file-label');
    const input = document.createElement('input'); input.type = 'file'; input.accept = 'image/jpeg,image/png,image/webp'; input.multiple = true; input.required = true; label.append(input);
    const submit = el('button', 'Upload photos', 'button primary'); submit.type = 'submit'; const feedback = el('p', '', 'form-feedback'); form.append(label, submit, feedback);
    form.addEventListener('submit', async (event) => {
      event.preventDefault(); const files = [...input.files];
      if (files.length + proof.photo_count < 2) { feedback.textContent = 'Select enough photos to reach two total.'; return; }
      if (files.length + proof.photo_count > 5) { feedback.textContent = 'Up to five proof photos are allowed per order.'; return; }
      submit.disabled = true; feedback.textContent = 'Uploading and saving photos…';
      try {
        for (const file of files) {
          const data = new FormData(); data.append('event_id', crypto.randomUUID()); data.append('route_id', route.route_id); data.append('order_id', stop.order_id); data.append('file', file);
          const result = await api('/pod', { method: 'POST', body: data }); await waitForEvent(result.event_id);
        }
        await openStop(route, stop);
      } catch (error) { feedback.textContent = error.message; submit.disabled = false; }
    }); root.append(form);
  }
  if (proof.ready_to_complete) root.append(button('Complete delivery', 'primary', () => completeDelivery(route, stop)));
  else if (proof.photo_count >= 2) root.append(el('p', 'Waiting for the proof to finish saving.', 'callout'));
}

function currentCoordinates() {
  return new Promise((resolve, reject) => {
    if (!navigator.geolocation) return reject(new Error('This device does not provide GPS location.'));
    navigator.geolocation.getCurrentPosition((position) => resolve({ latitude: position.coords.latitude, longitude: position.coords.longitude }), () => reject(new Error('Allow location access to record this delivery status.')), { enableHighAccuracy: true, timeout: 10000, maximumAge: 30000 });
  });
}

async function sendEvent(event) {
  const id = crypto.randomUUID(); const timestamp = new Date().toISOString(); let body;
  if (event.event_type === 'route.started') body = { event_id: id, event_type: event.event_type, route_id: event.route_id, timestamp };
  else if (event.event_type === 'pickup.confirmed') body = { event_id: id, event_type: event.event_type, route_id: event.route_id, scanned_order_ids: event.scanned_order_ids, timestamp };
  else if (event.event_type === 'delivery.otp_verified') body = { event_id: id, event_type: event.event_type, route_id: event.route_id, order_id: event.order_id, timestamp };
  else {
    const coords = event.latitude == null ? await currentCoordinates() : { latitude: event.latitude, longitude: event.longitude };
    body = { event_id: id, event_type: event.event_type, current_route_id: event.current_route_id || state.activeRoute?.route_id || null, order_id: event.order_id || null, latitude: coords.latitude, longitude: coords.longitude, timestamp };
  }
  const queued = await queueDriverEvent(body);
  try {
    const result = await api('/events', { method: 'POST', body: JSON.stringify(body) });
    if (body.event_type === 'driver.location.updated') await outboxRequest('readwrite', 'delete', body.event_id);
    else await outboxRequest('readwrite', 'put', { ...queued, submitted: true });
    return result;
  } catch (error) {
    if (navigator.onLine === false || error.status >= 500 || error instanceof TypeError) {
      showMessage('Saved on this device. It will sync when the connection returns.', 'info');
      return { status: 'queued', event_id: body.event_id };
    }
    throw error;
  }
}

async function replayOutbox() {
  const pending = (await outboxRequest('readonly', 'all')).sort((left, right) => left.created_at - right.created_at);
  for (const item of pending) {
    if (item.submitted) continue;
    try {
      await api('/events', { method: 'POST', body: JSON.stringify(item.body) });
      if (item.body.event_type === 'driver.location.updated') await outboxRequest('readwrite', 'delete', item.event_id);
      else await outboxRequest('readwrite', 'put', { ...item, submitted: true });
    } catch (error) {
      if (navigator.onLine === false || error.status >= 500 || error instanceof TypeError) break;
      if (error.status === 401) break;
      if (error.status >= 400) {
        await outboxRequest('readwrite', 'delete', item.event_id);
        showMessage(error.message, 'error');
      }
    }
  }
}

async function waitForEvent(eventId) {
  const deadline = Date.now() + 35000;
  while (Date.now() < deadline) {
    await replayOutbox();
    try {
      const response = await api(`/events/status?event_id=${encodeURIComponent(eventId)}`); const item = response.events?.[0];
      if (item?.status === 'committed') { await outboxRequest('readwrite', 'delete', eventId); return item; }
      if (item?.status === 'rejected') { await outboxRequest('readwrite', 'delete', eventId); throw new Error(item.reject_reason || 'The update was rejected.'); }
    } catch (error) {
      if (error.status && error.status < 500) throw error;
    }
    await new Promise((resolve) => setTimeout(resolve, 1200));
  }
  throw new Error('The update is saved on this device and will sync when the service is reachable.');
}

async function startRoute(route) {
  try {
    await api(`/routes/${route.route_id}/accept`, { method: 'POST', body: '{}' });
    state.activeRoute = await api(`/routes/${route.route_id}`);
    const receipt = await sendEvent({ event_type: 'route.started', route_id: route.route_id });
    await waitForEvent(receipt.event_id);
    showMessage('Route started. Confirm warehouse pickup before leaving.', 'success'); await refresh(); showTab('route');
  } catch (error) { showMessage(error.message, 'error'); await refresh(); }
}
async function confirmPickup(route) {
  try {
    const ids = route.stops.filter((stop) => stop.status === 'pending').map((stop) => stop.order_id);
    const receipt = await sendEvent({ event_type: 'pickup.confirmed', route_id: route.route_id, scanned_order_ids: ids });
    showMessage('Pickup sent. Waiting for it to be recorded.', 'info'); await waitForEvent(receipt.event_id); await refresh(); showTab('route');
  } catch (error) { showMessage(error.message, 'error'); }
}
async function recordArrival(route, stop) {
  try { const receipt = await sendEvent({ event_type: 'stop.arrived', current_route_id: route.route_id, order_id: stop.order_id }); await waitForEvent(receipt.event_id); await refresh(); const updated = state.activeRoute?.stops.find((item) => item.order_id === stop.order_id) || stop; await openStop(state.activeRoute, updated); }
  catch (error) { showMessage(error.message, 'error'); }
}
async function completeDelivery(route, stop) {
  try {
    const proof = await api(`/routes/${route.route_id}/stops/${stop.order_id}/proof`);
    if (!proof.ready_to_complete) throw new Error('Verify the customer code and save at least two photos first.');
    const receipt = await sendEvent({ event_type: 'delivery.completed', current_route_id: route.route_id, order_id: stop.order_id });
    showMessage('Completion sent. Waiting for the database update.', 'info'); await waitForEvent(receipt.event_id); await refresh(); showTab('route'); showMessage('Delivery completed and saved.', 'success');
  } catch (error) { showMessage(error.message, 'error'); }
}

function renderHistory() {
  const root = $('#view-history'); root.replaceChildren(); const content = card('Delivery history', 'Completed routes and outcomes for every stop.');
  if (!state.history.length) content.append(el('p', 'No completed route history yet.', 'empty-state'));
  for (const route of state.history) {
    const section = el('section', undefined, 'history-route'); const header = el('div', undefined, 'history-row');
    header.append(el('strong', `${route.warehouse.name} · ${fmtDate(route.completed_at || route.started_at)}`), statusPill(route.status)); section.append(header);
    for (const stop of route.stops) { const row = el('div', undefined, 'history-stop'); row.append(el('span', `${stop.sequence}. ${stop.recipient_name} · ${stop.delivery_address}`), statusPill(stop.status)); section.append(row); }
    content.append(section);
  }
  if (state.historyHasMore) content.append(button('Load older routes', 'secondary', loadMoreHistory));
  root.append(content);
}

async function loadMoreHistory() {
  try {
    const page = await api(`/history?offset=${state.history.length}&limit=20`);
    const known = new Set(state.history.map((route) => route.route_id));
    state.history.push(...page.items.filter((route) => !known.has(route.route_id)));
    state.historyHasMore = page.next_offset !== null;
    renderHistory();
  } catch (error) { showMessage(error.message, 'error'); }
}

function renderVehicle() {
  const root = $('#view-vehicle'); root.replaceChildren(); const existing = state.dashboard?.driver.vehicle;
  const content = card('Vehicle details', 'Register the vehicle details used for route capacity and dispatch.');
  if (existing) {
    const current = el('div', undefined, 'vehicle-current'); current.append(statusPill('available'), el('strong', `${existing.registration_number} · ${existing.type.replaceAll('_', ' ')}`), el('span', `${existing.max_weight_kg} kg · ${existing.max_volume_m3} m³`, 'muted')); content.append(current);
  }
  const form = el('form', undefined, 'vehicle-form'); const inputs = {};
  const typeLabel = el('label', 'Vehicle type', 'field'); const type = document.createElement('select');
  for (const [value, label] of [['two_wheeler','Two wheeler'],['three_wheeler','Three wheeler'],['van','Van'],['light_truck','Light truck']]) { const option = el('option', label); option.value = value; type.append(option); }
  typeLabel.append(type); inputs.type = type; form.append(typeLabel);
  for (const [name, label, step] of [['registration_number','Registration number',null],['max_weight_kg','Maximum weight (kg)','0.001'],['max_volume_m3','Maximum volume (m³)','0.0001']]) {
    const wrap = el('label', label, 'field'); const input = document.createElement('input'); input.required = true; input.name = name;
    if (step) { input.type = 'number'; input.min = step; input.step = step; } else { input.type = 'text'; input.maxLength = 100; input.autocomplete = 'off'; }
    wrap.append(input); form.append(wrap); inputs[name] = input;
  }
  const submit = el('button', existing ? 'Replace vehicle' : 'Add vehicle', 'button primary'); submit.type = 'submit'; const feedback = el('p', '', 'form-feedback'); form.append(submit, feedback);
  if (state.activeRoute) { form.querySelectorAll('input,select,button').forEach((input) => { input.disabled = true; }); feedback.textContent = 'Vehicle details cannot change while a route is active.'; }
  form.addEventListener('submit', async (event) => {
    event.preventDefault(); submit.disabled = true; feedback.textContent = 'Saving vehicle…';
    try { await api('/vehicle', { method: 'POST', body: JSON.stringify({ type: inputs.type.value, registration_number: inputs.registration_number.value.trim(), max_weight_kg: Number(inputs.max_weight_kg.value), max_volume_m3: Number(inputs.max_volume_m3.value) }) }); await refresh(); feedback.textContent = 'Vehicle saved and assigned to your profile.'; showMessage('Vehicle details saved.', 'success'); }
    catch (error) { feedback.textContent = error.message; submit.disabled = false; }
  });
  content.append(form); root.append(content);
}

function showTab(name) {
  state.currentTab = name;
  if (name !== 'route') state.selectedOrder = null;
  document.querySelectorAll('.tab').forEach((tab) => tab.classList.toggle('active', tab.dataset.tab === name));
  document.querySelectorAll('.view').forEach((view) => view.classList.toggle('active', view.id === `view-${name}`));
  if (name === 'route') renderRoute();
}
async function toggleAvailability() {
  const status = state.dashboard?.driver.status;
  if (!['available', 'offline'].includes(status)) return;
  try {
    const next = status === 'available' ? 'offline' : 'available';
    await api('/availability', { method: 'POST', body: JSON.stringify({ status: next }) });
    await refresh(); showMessage(`You are now ${next}.`, 'success');
  } catch (error) { showMessage(error.message, 'error'); }
}
async function refresh() {
  try {
    state.dashboard = await api('/dashboard'); state.activeRoute = state.dashboard.active_routes[0] || null;
    state.history = state.dashboard.history; state.historyHasMore = state.dashboard.history_has_more;
    $('#route-tab-count').textContent = String(state.activeRoute?.stops.filter((stop) => stop.status === 'pending').length || 0);
    $('#connection-state').textContent = 'Live · refreshed'; $('#connection-state').classList.add('online');
    $('#last-updated').textContent = `Updated ${new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}`;
    if (state.currentTab === 'overview') renderOverview();
    if (state.currentTab === 'route') {
      const stop = state.activeRoute?.stops.find((item) => item.order_id === state.selectedOrder);
      if (stop && state.activeRoute?.status === 'in_progress') void openStop(state.activeRoute, stop);
      else { state.selectedOrder = null; renderRoute(); }
    }
    if (state.currentTab === 'history') renderHistory();
    if (state.currentTab === 'vehicle') renderVehicle();
  } catch (error) { $('#connection-state').textContent = 'Connection issue'; $('#connection-state').classList.remove('online'); showMessage(error.message, 'error'); }
}
function toggleGps() {
  const button = $('#location-button');
  if (state.gpsWatch !== null) { navigator.geolocation.clearWatch(state.gpsWatch); state.gpsWatch = null; button.textContent = 'Enable GPS'; button.classList.remove('gps-active'); showMessage('GPS tracking paused on this device.'); return; }
  if (!navigator.geolocation) { showMessage('GPS location is not available in this browser.', 'error'); return; }
  button.disabled = true;
  state.gpsWatch = navigator.geolocation.watchPosition(async (position) => {
    if (Date.now() - state.lastGpsAt < 20000) return; state.lastGpsAt = Date.now();
    try { await sendEvent({ event_type: 'driver.location.updated', latitude: position.coords.latitude, longitude: position.coords.longitude, current_route_id: state.activeRoute?.route_id || null }); }
    catch (error) { showMessage(`Location update failed: ${error.message}`, 'error'); }
  }, () => { state.gpsWatch = null; showMessage('Location permission was denied. Allow it in browser settings to share your position.', 'error'); }, { enableHighAccuracy: true, maximumAge: 15000, timeout: 15000 });
  button.disabled = false; button.textContent = 'GPS is on'; button.classList.add('gps-active'); showMessage('GPS enabled. Location updates are sent about every 20 seconds while this page is open.', 'success');
}

document.querySelectorAll('.tab').forEach((tab) => tab.addEventListener('click', () => showTab(tab.dataset.tab)));
$('#refresh-button').addEventListener('click', refresh); $('#location-button').addEventListener('click', toggleGps);
$('#availability-button').addEventListener('click', toggleAvailability);
$('#logout-button').addEventListener('click', async () => { try { await fetch('/auth/logout', { method: 'POST', credentials: 'same-origin' }); } finally { location.assign('/login'); } });
window.addEventListener('online', () => { void replayOutbox(); void refresh(); });
void openOutbox().then(replayOutbox).catch((error) => showMessage(error.message, 'error'));
refresh(); window.setInterval(refresh, 25000);
