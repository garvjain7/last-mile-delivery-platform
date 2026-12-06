import { merchantRequest as request } from '/static/shared/js/merchant/api.js';
import { API, STATUS_LABELS, bootMerchantPage, button, node, showMessage, showToast } from '../shell.js';

const tabs = [
  ['all', 'All'], ['placed', 'New'], ['sent', 'Sent'], ['pending', 'At warehouse'],
  ['pending,assigned,out_for_delivery', 'In delivery'], ['delivered', 'Delivered'], ['attempt_failed,returned', 'Exceptions'], ['cancelled', 'Cancelled'],
];

function localDateTimeValue(value) {
  if (!value) return '';
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return '';
  return new Date(date.getTime() - date.getTimezoneOffset() * 60000).toISOString().slice(0, 16);
}

function normalizedDate(value) {
  if (!value) return '';
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? '' : date.toISOString();
}

async function render(root) {
  const params = new URLSearchParams(location.search);
  const requestedStatus = params.get('status') || 'all';
  const state = { status: tabs.some(([key]) => key === requestedStatus) ? requestedStatus : 'all', q: params.get('q') || '', from: normalizedDate(params.get('from')), to: normalizedDate(params.get('to')), cursor: null, selected: new Map() };
  const intro = node('div', '', 'page-intro'); intro.append(node('div', '', '')); intro.firstChild.append(node('h2', 'Orders'), node('p', 'Search and fulfil orders placed by your customers.')); root.replaceChildren(intro);
  const tabsNode = node('div', '', 'merchant-tabs'); tabsNode.setAttribute('role', 'tablist'); root.append(tabsNode);
  const panel = node('section', '', 'panel merchant-content-panel'); root.append(panel);
  const toolbar = node('div', '', 'toolbar merchant-order-filters');
  const searchLabel = node('label', 'Search by tracking token or recipient'); const search = node('input'); search.type = 'search'; search.maxLength = 100; search.placeholder = '10-letter tracking code or recipient name'; search.value = state.q; searchLabel.append(search);
  const fromLabel = node('label', 'From'); const from = node('input'); from.type = 'datetime-local'; fromLabel.append(from);
  const toLabel = node('label', 'To'); const to = node('input'); to.type = 'datetime-local'; toLabel.append(to);
  from.value = localDateTimeValue(state.from); to.value = localDateTimeValue(state.to);
  toolbar.append(searchLabel, fromLabel, toLabel); panel.append(toolbar);
  const selectionBar = node('div', '', 'merchant-selection-bar'); selectionBar.hidden = true; panel.append(selectionBar);
  const resultArea = node('div'); panel.append(resultArea);
  const loadMore = button('Load more', 'button button-secondary'); loadMore.hidden = true; panel.append(loadMore);
  let timer; let requestSequence=0;

  function syncUrl() {
    const url = new URL(window.location.href);
    state.status === 'all' ? url.searchParams.delete('status') : url.searchParams.set('status', state.status);
    state.q ? url.searchParams.set('q', state.q) : url.searchParams.delete('q');
    state.from ? url.searchParams.set('from', normalizedDate(state.from)) : url.searchParams.delete('from');
    state.to ? url.searchParams.set('to', normalizedDate(state.to)) : url.searchParams.delete('to');
    history.replaceState(null, '', url.pathname + url.search);
  }
  function renderTabs() {
    tabsNode.replaceChildren();
    for (const [key, label] of tabs) {
      const tab = button(label, `merchant-tab${state.status === key ? ' is-active' : ''}`);
      tab.setAttribute('role', 'tab'); tab.setAttribute('aria-selected', String(state.status === key));
      tab.addEventListener('click', () => { state.status = key; state.selected.clear(); renderTabs(); load(); }); tabsNode.append(tab);
    }
  }
  async function bulkSend() {
    const ids = [...state.selected.keys()];
    const dialog = document.createElement('dialog'); const form = document.createElement('form'); form.method = 'dialog';
    form.append(node('h2', `Send ${ids.length} selected orders?`), node('p', 'Order dimensions are customer estimates. Confirm you checked parcel weight and volume before handoff.'));
    const label = node('label', ''); const check = node('input'); check.type = 'checkbox'; check.required = true; label.append(check, document.createTextNode(' I have checked parcel weight and volume')); form.append(label);
    const actions = node('div', '', 'dialog-actions'); const cancel = button('Cancel', 'button button-secondary'); cancel.type = 'submit'; cancel.value = 'cancel';
    const submit = button('Send selected', 'button button-primary'); submit.type = 'submit'; submit.value = 'send'; actions.append(cancel, submit); form.append(actions); dialog.append(form); document.body.append(dialog);
    form.addEventListener('submit', async (event) => {
      if (event.submitter?.value === 'cancel') return;
      event.preventDefault(); if (!check.checked) return; submit.disabled = true;
      try {
        const result = await request(`${API}/orders/bulk-send`, {method:'POST', body:JSON.stringify({order_ids:ids, parcel_confirmed:true})});
        dialog.close(); dialog.remove(); state.selected.clear();
        const summary = document.createElement('dialog'); const resultForm = document.createElement('form'); resultForm.method = 'dialog';
        resultForm.append(node('h2', 'Bulk send results'));
        const resultList = node('ul', '', 'merchant-result-list');
        for (const item of result.results) resultList.append(node('li', `${item.order_id}: ${item.ok ? item.status : item.error_code}`));
        resultForm.append(resultList); const close = button('Close', 'button button-primary'); close.type = 'submit'; resultForm.append(close);
        summary.append(resultForm); document.body.append(summary); resultForm.addEventListener('submit', () => summary.remove()); summary.showModal();
        await load();
      } catch (error) { showToast(error.message, 'error'); submit.disabled = false; }
    });
    dialog.addEventListener('close', () => dialog.remove()); dialog.showModal();
  }
  function renderSelectionBar() {
    selectionBar.replaceChildren(); selectionBar.hidden = state.selected.size === 0;
    if (!state.selected.size) return;
    selectionBar.append(node('span', `${state.selected.size} selected`));
    if (state.status === 'placed' || state.status === 'all') {
      const send = button('Send selected', 'button button-primary button-small'); send.addEventListener('click', bulkSend); selectionBar.append(send);
    }
    if (state.status === 'sent') {
      const labels = button('Print labels', 'button button-primary button-small');
      labels.addEventListener('click', () => { location.href = `/merchant/labels?ids=${[...state.selected.keys()].map(encodeURIComponent).join(',')}`; });
      selectionBar.append(labels);
    }
    const clear = button('Clear selection', 'button button-quiet button-small'); clear.addEventListener('click', () => { state.selected.clear(); load(); }); selectionBar.append(clear);
  }
  async function load(append = false) {
    const sequence=++requestSequence;
    if (!append) { state.cursor = null; state.selected.clear(); }
    syncUrl(); renderSelectionBar();
    if (!append) showMessage(resultArea, 'Loading orders…', 'Retrieving merchant orders.');
    else loadMore.disabled = true;
    const query = new URLSearchParams({limit:'25'});
    if (state.status !== 'all') query.set('status', state.status);
    if (state.q.trim()) query.set('q', state.q.trim());
    if (state.from) query.set('from', normalizedDate(state.from));
    if (state.to) query.set('to', normalizedDate(state.to));
    if (append && state.cursor) query.set('cursor', state.cursor);
    try {
      const data = await request(`${API}/orders?${query}`);
      if(sequence!==requestSequence)return;
      if (!append) resultArea.replaceChildren();
      if (!append && !data.items.length) { showMessage(resultArea, 'No orders match these filters', 'New customer orders will appear here.'); loadMore.hidden = true; return; }
      let table = resultArea.querySelector('table'); let body;
      if (!table) {
        const wrap = node('div', '', 'table-wrap'); table = node('table'); const head = node('thead'); const row = node('tr');
        if (state.status === 'all' || state.status === 'placed' || state.status === 'sent') row.append(node('th', 'Select'));
        for (const title of ['Tracking token','Recipient','Delivery address','Parcel','Status','Created at']) row.append(node('th', title));
        head.append(row); body = node('tbody'); table.append(head, body); wrap.append(table); resultArea.append(wrap);
      } else body = table.querySelector('tbody');
      for (const order of data.items) {
        const row = node('tr');
        if (state.status === 'all' || state.status === 'placed' || state.status === 'sent') {
          const selectCell = node('td');
          if (((state.status === 'all' || state.status === 'placed') && order.status === 'placed') || (state.status === 'sent' && order.status === 'sent')) {
            const checkbox = node('input'); checkbox.type = 'checkbox'; checkbox.checked = state.selected.has(order.id); checkbox.setAttribute('aria-label', `Select ${order.tracking_token}`);
            checkbox.addEventListener('click', (event) => event.stopPropagation());
            checkbox.addEventListener('change', () => {
              if (checkbox.checked && !state.selected.has(order.id) && state.selected.size >= 50) {
                checkbox.checked = false; showToast('Select up to 50 orders at a time.', 'error'); return;
              }
              checkbox.checked ? state.selected.set(order.id, true) : state.selected.delete(order.id); renderSelectionBar();
            }); selectCell.append(checkbox);
          }
          row.append(selectCell);
        }
        const ref = node('td'); const link = node('a', order.tracking_token, 'merchant-order-link'); link.href = `/merchant/orders/${encodeURIComponent(order.id)}`; ref.append(link);
        row.append(ref, node('td', `${order.recipient.name} · ${order.recipient.phone}`), node('td', order.delivery_address, 'merchant-address-cell'),
          node('td', `${order.parcel.weight_kg} kg · ${order.parcel.volume_m3} m³`), node('td', STATUS_LABELS[order.status] || order.status),
          node('td', new Date(order.created_at).toLocaleString()));
        row.addEventListener('click', (event) => { if (!event.target.closest('input,a,button')) location.href = `/merchant/orders/${encodeURIComponent(order.id)}`; });
        body.append(row);
      }
      state.cursor = data.next_cursor; loadMore.hidden = !state.cursor; renderSelectionBar();
    } catch (error) { if(sequence===requestSequence)showMessage(resultArea, 'Orders could not be loaded', error.message, {error:true, retry:() => load(append)}); }
    finally { if(sequence===requestSequence)loadMore.disabled = false; }
  }
  renderTabs();
  search.addEventListener('input', () => { state.q = search.value; clearTimeout(timer); timer = setTimeout(() => load(), 250); });
  from.addEventListener('change', () => { state.from = from.value; load(); });
  to.addEventListener('change', () => { state.to = to.value; load(); });
  loadMore.addEventListener('click', () => load(true));
  window.addEventListener('merchant:refresh', () => load());
  window.addEventListener('popstate', () => { const next = new URLSearchParams(location.search); const status = next.get('status') || 'all'; state.status = tabs.some(([key]) => key === status) ? status : 'all'; state.q = next.get('q') || ''; state.from = normalizedDate(next.get('from')); state.to = normalizedDate(next.get('to')); search.value = state.q; from.value = localDateTimeValue(state.from); to.value = localDateTimeValue(state.to); renderTabs(); load(); });
  await load();
}

await bootMerchantPage('Orders', 'orders', render);
