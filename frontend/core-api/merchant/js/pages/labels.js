import { merchantRequest as request } from '/static/shared/js/merchant/api.js';
import { qrcode } from '../vendor/qrcode-generator.mjs';
import { API, bootMerchantPage, button, node, showMessage } from '../shell.js';

function buildQr(value) {
  const code = qrcode(0, 'M'); code.addData(value); code.make();
  const count = code.getModuleCount(); const quietZone = 4; const size = count + quietZone * 2;
  const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  svg.setAttribute('viewBox', `0 0 ${size} ${size}`); svg.setAttribute('role', 'img'); svg.setAttribute('aria-label', 'Tracking QR code');
  const bg = document.createElementNS(svg.namespaceURI, 'rect'); bg.setAttribute('width', String(size)); bg.setAttribute('height', String(size)); bg.setAttribute('fill', 'white'); svg.append(bg);
  for (let r=0;r<count;r+=1) for (let c=0;c<count;c+=1) if (code.isDark(r,c)) {
    const cell = document.createElementNS(svg.namespaceURI, 'rect'); cell.setAttribute('x', String(c + quietZone)); cell.setAttribute('y', String(r + quietZone));
    cell.setAttribute('width', '1'); cell.setAttribute('height', '1'); cell.setAttribute('fill', '#111'); svg.append(cell);
  }
  return svg;
}

async function render(root) {
  const query = new URLSearchParams(location.search); const ids = [...new Set((query.get('ids') || '').split(',').filter(Boolean))];
  root.replaceChildren();
  const intro = node('div', '', 'page-intro'); intro.append(node('div')); intro.firstChild.append(node('h2', 'Print shipping labels'), node('p', 'One A6 page per sent order. Verify destination and parcel before printing.'));
  const print = button('Print labels', 'button button-primary'); print.addEventListener('click', () => window.print()); intro.append(print); root.append(intro);
  const skippedPanel = node('section', '', 'panel merchant-content-panel'); skippedPanel.hidden = true; root.append(skippedPanel);
  const preview = node('div', '', 'merchant-label-preview'); root.append(preview);
  async function load() {
    showMessage(preview, 'Preparing labels…', 'Loading eligible sent orders.');
    if (!ids.length) { showMessage(preview, 'No orders selected', 'Open the Sent tab, select sent orders, then choose Print labels.'); return; }
    try {
      const result = await request(`${API}/orders/labels`, {method:'POST', body:JSON.stringify({order_ids:ids})});
      preview.replaceChildren(); skippedPanel.replaceChildren();
      if (result.skipped.length) {
        skippedPanel.hidden = false; skippedPanel.append(node('h3', 'Skipped orders'));
        const list = node('ul'); for (const item of result.skipped) list.append(node('li', `${item.order_id}: ${item.reason.replaceAll('_',' ')}`));
        skippedPanel.append(list);
      } else skippedPanel.hidden = true;
      if (!result.labels.length) showMessage(preview, 'No printable labels', 'Only sent orders with a warehouse assignment can be printed.');
      for (const label of result.labels) {
        const card = node('article', '', 'merchant-label');
        const head = node('header'); head.append(node('h2', label.merchant_name), node('strong', label.tracking_token, 'merchant-label-code')); card.append(head);
        const top = node('div', '', 'merchant-label-top'); top.append(buildQr(label.track_url));
        const warehouse = node('div'); warehouse.append(node('h3', 'Destination warehouse'), node('strong', `${label.warehouse.code} · ${label.warehouse.name}`), node('p', label.warehouse.address)); top.append(warehouse); card.append(top);
        const recipient = node('section'); recipient.append(node('h3', 'Deliver to'), node('strong', label.recipient_name), node('p', label.delivery_address)); card.append(recipient);
        card.append(node('p', `Parcel: ${label.parcel.weight_kg} kg · ${label.parcel.volume_m3} m³`, 'merchant-label-parcel'));
        const footer = node('footer'); const link = node('a', 'Open tracking page'); link.href = label.track_url; link.target = '_blank'; link.rel = 'noopener'; footer.append(link); card.append(footer); preview.append(card);
      }
    } catch (error) { showMessage(preview, 'Labels could not be loaded', error.message, {error:true, retry:load}); }
  }
  await load();
}

await bootMerchantPage('Print labels', 'labels', render);
