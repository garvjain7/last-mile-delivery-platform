import { merchantRequest as request } from '/static/shared/js/merchant/api.js';
import { API, bootMerchantPage, button, node, showMessage } from '../shell.js';

const tiles = [
  ['placed', 'placed', 'New'], ['sent', 'sent', 'Sent'], ['pending,assigned,out_for_delivery', 'in_delivery', 'In delivery'],
  ['delivered', 'delivered', 'Delivered'], ['attempt_failed,returned', 'exceptions', 'Exceptions'], ['cancelled', 'cancelled', 'Cancelled'],
];

async function render(root) {
  async function load() {
    showMessage(root, 'Loading dashboard…', 'Retrieving current order counts.');
    try {
      const data = await request(`${API}/dashboard`);
      root.replaceChildren();
      const grid = node('section', '', 'kpi-grid'); grid.setAttribute('aria-label', 'Order counts');
      for (const [statuses, key, label] of tiles) {
        const link = node('a', '', 'kpi-card'); link.href = `/merchant/orders?status=${encodeURIComponent(statuses)}`;
        link.append(node('span', label, 'kpi-label'), node('strong', data.counts[key] ?? 0, 'kpi-value'));
        grid.append(link);
      }
      root.append(grid);
      const panel = node('section', '', 'panel merchant-content-panel');
      const heading = node('div', '', 'panel-heading'); heading.append(node('h2', 'Needs action'), node('p', 'Oldest placed orders first'));
      panel.append(heading);
      if (!data.needs_action.length) {
        panel.append(node('p', 'No orders waiting for handoff.', 'merchant-empty'));
      } else {
        const tableWrap = node('div', '', 'table-wrap'); const table = node('table');
        const thead = node('thead'); const headRow = node('tr');
        for (const title of ['Tracking token', 'Recipient', 'Delivery address', 'Parcel', 'Created', '']) headRow.append(node('th', title));
        thead.append(headRow); const tbody = node('tbody');
        for (const order of data.needs_action) {
          const row = node('tr'); row.append(node('td', order.tracking_token), node('td', `${order.recipient.name} · ${order.recipient.phone}`),
            node('td', order.delivery_address), node('td', `${order.parcel.weight_kg} kg · ${order.parcel.volume_m3} m³`),
            node('td', new Date(order.created_at).toLocaleString()));
          const action = node('td'); const review = button('Review', 'button button-primary button-small');
          review.textContent = 'Send';
          review.addEventListener('click', () => { window.location.href = `/merchant/orders/${encodeURIComponent(order.id)}`; });
          action.append(review); row.append(action); tbody.append(row);
        }
        table.append(thead, tbody); tableWrap.append(table); panel.append(tableWrap);
      }
      const notifications = node('p', `Unread notifications: ${data.unread_notifications}`);
      const notificationsLink = node('a', 'Open notifications', 'text-link'); notificationsLink.href = '/merchant/notifications';
      panel.append(notifications, notificationsLink); root.append(panel);
    } catch (error) { showMessage(root, 'Dashboard could not be loaded', error.message, {error: true, retry: load}); }
  }
  await load();
  window.addEventListener('merchant:refresh', load);
}

await bootMerchantPage('Dashboard', 'dashboard', render);
