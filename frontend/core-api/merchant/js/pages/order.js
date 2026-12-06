import { merchantRequest as request } from '/static/shared/js/merchant/api.js';
import { API, STATUS_LABELS, bootMerchantPage, button, node, showMessage, showToast } from '../shell.js';

async function render(root) {
  const parts = location.pathname.split('/').filter(Boolean);
  const orderId = parts.at(-1);
  const area = node('div'); root.replaceChildren(area);
  async function load() {
    showMessage(area, 'Loading order…', 'Retrieving order and status history.');
    try {
      const order = await request(`${API}/orders/${encodeURIComponent(orderId)}`);
      area.replaceChildren();
      const header = node('div', '', 'page-intro merchant-order-heading');
      const title = node('div'); title.append(node('p', 'ORDER DETAIL', 'eyebrow'), node('h2', order.tracking_token), node('p', STATUS_LABELS[order.status] || order.status));
      const back = node('a', 'Back to orders', 'button button-secondary'); back.href = '/merchant/orders';
      header.append(title, back); area.append(header);

      const recipient = node('section', '', 'panel merchant-content-panel');
      recipient.append(node('h3', 'Recipient'), node('p', order.recipient.name), node('p', order.recipient.phone),
        node('h3', 'Delivery address'), node('p', order.delivery_address),
        node('h3', 'Delivery window'), node('p', order.delivery_window.earliest && order.delivery_window.latest
          ? `${new Date(order.delivery_window.earliest).toLocaleString()} – ${new Date(order.delivery_window.latest).toLocaleString()}` : 'No delivery window provided'),
        node('h3', 'Parcel'), node('p', `${order.parcel.weight_kg} kg · ${order.parcel.volume_m3} m³`),
        node('h3', 'Created'), node('p', new Date(order.created_at).toLocaleString()));
      if (order.warehouse) {
        recipient.append(node('h3', 'Drop the parcel here'), node('p', `${order.warehouse.code} · ${order.warehouse.name}`), node('p', order.warehouse.address));
      }
      const actions = node('div', '', 'merchant-detail-actions');
      if (order.status === 'placed') {
        const send = button('Send to warehouse', 'button button-primary'); send.addEventListener('click', () => sendDialog(order)); actions.append(send);
        const reject = button('Reject order', 'button button-secondary'); reject.addEventListener('click', () => rejectDialog()); actions.append(reject);
      } else if (order.status === 'sent') {
        const print = button('Print label', 'button button-primary'); print.addEventListener('click', () => { location.href = `/merchant/labels?ids=${encodeURIComponent(order.id)}`; }); actions.append(print);
      }
      if (actions.childElementCount) recipient.append(actions);
      area.append(recipient);

      const timelinePanel = node('section', '', 'panel merchant-content-panel'); timelinePanel.append(node('h3', 'Order timeline'));
      const timeline = node('ol', '', 'merchant-timeline');
      for (const event of order.timeline) {
        const entry = node('li'); const detail = node('div');
        detail.append(node('strong', STATUS_LABELS[event.status] || event.status), node('span', new Date(event.at).toLocaleString()));
        const actor = node('p', `Updated by ${event.actor_type}`);
        if (event.reason_code) actor.append(document.createTextNode(` · ${event.reason_code.replaceAll('_', ' ')}`));
        if (event.note) actor.append(node('p', event.note));
        entry.append(detail, actor); timeline.append(entry);
      }
      if (!order.timeline.length) timelinePanel.append(node('p', 'No status history yet.'));
      else timelinePanel.append(timeline);
      area.append(timelinePanel);
    } catch (error) { showMessage(area, 'Order could not be loaded', error.message, {error:true, retry:load}); }
  }

  function sendDialog(order) {
    const dialog = document.createElement('dialog'); const form = document.createElement('form');
    form.append(node('h2', 'Confirm parcel and send'), node('p', 'The system assigns the nearest active warehouse to the delivery address.'));
    const weight = node('input'); weight.name = 'weight_kg'; weight.type = 'number'; weight.min = '0.001'; weight.step = '0.001'; weight.required = true; weight.value = order.parcel.weight_kg;
    const volume = node('input'); volume.name = 'volume_m3'; volume.type = 'number'; volume.min = '0.0001'; volume.step = '0.0001'; volume.required = true; volume.value = order.parcel.volume_m3;
    const internalRef = node('input'); internalRef.name = 'internal_ref'; internalRef.value = order.merchant_order_ref === order.tracking_token ? '' : order.merchant_order_ref;
    const labelWeight = node('label', 'Packed weight (kg)'); labelWeight.append(weight);
    const labelVolume = node('label', 'Packed volume (m³)'); labelVolume.append(volume);
    const labelRef = node('label', 'Optional merchant reference'); labelRef.append(internalRef);
    const confirmed = node('input'); confirmed.type = 'checkbox'; confirmed.required = true;
    const confirmLabel = node('label', ''); confirmLabel.className = 'merchant-check-label'; confirmLabel.append(confirmed, document.createTextNode(' I confirm the parcel weight and volume'));
    form.append(labelWeight, labelVolume, labelRef, confirmLabel);
    const actions = node('div', '', 'dialog-actions'); const cancel = button('Cancel', 'button button-secondary'); cancel.type = 'submit'; cancel.value = 'cancel';
    const submit = button('Send to warehouse', 'button button-primary'); submit.type = 'submit'; submit.value = 'send'; submit.disabled = true;
    confirmed.addEventListener('change', () => { submit.disabled = !confirmed.checked; }); actions.append(cancel, submit); form.append(actions); dialog.append(form); document.body.append(dialog);
    form.addEventListener('submit', async (event) => {
      if (event.submitter?.value === 'cancel') return;
      event.preventDefault(); if (!confirmed.checked) return; submit.disabled = true;
      try {
        await request(`${API}/orders/${encodeURIComponent(order.id)}/send`, {method:'POST', body:JSON.stringify({
          parcel_confirmed:true, parcel:{weight_kg:Number(weight.value),volume_m3:Number(volume.value)}, internal_ref:internalRef.value.trim() || null,
        })});
        dialog.close(); showToast('Order sent. Warehouse assignment updated.'); await load();
      } catch (error) {
        if (error.status === 409 && error.code === 'INVALID_STATE') { showToast('This order changed; reloaded.', 'error'); await load(); }
        else showToast(error.message, 'error');
        submit.disabled = !confirmed.checked;
      }
    });
    dialog.addEventListener('close', () => dialog.remove()); dialog.showModal();
  }

  function rejectDialog() {
    const dialog = document.createElement('dialog'); const form = document.createElement('form'); form.append(node('h2', 'Reject order'));
    const reason = node('select'); reason.required = true;
    for (const [value, label] of [['','Choose a reason'],['out_of_stock','Out of stock'],['invalid_customer_details','Invalid customer details'],['unable_to_fulfil','Unable to fulfil'],['customer_requested','Customer requested'],['other','Other']]) {
      const option = node('option', label); option.value = value; reason.append(option);
    }
    const note = node('textarea'); note.maxLength = 500;
    reason.addEventListener('change', () => { note.required = reason.value === 'other'; });
    const reasonLabel = node('label', 'Reason'); reasonLabel.append(reason);
    const noteLabel = node('label', 'Note (required for Other)'); noteLabel.append(note); form.append(reasonLabel, noteLabel);
    const actions = node('div', '', 'dialog-actions'); const cancel = button('Cancel', 'button button-secondary'); cancel.type = 'submit'; cancel.value = 'cancel';
    const submit = button('Reject order', 'button button-primary'); submit.type = 'submit'; submit.value = 'reject'; actions.append(cancel, submit); form.append(actions); dialog.append(form); document.body.append(dialog);
    form.addEventListener('submit', async (event) => {
      if (event.submitter?.value === 'cancel') return;
      event.preventDefault(); submit.disabled = true;
      try {
        await request(`${API}/orders/${encodeURIComponent(orderId)}/reject`, {method:'POST',body:JSON.stringify({reason_code:reason.value,note:note.value.trim()||null})});
        dialog.close(); await load(); showToast('Order rejected.');
      } catch (error) {
        if (error.status === 409 && error.code === 'INVALID_STATE') { showToast('This order changed; reloaded.', 'error'); await load(); }
        else showToast(error.message, 'error');
        submit.disabled = false;
      }
    });
    dialog.addEventListener('close', () => dialog.remove()); dialog.showModal();
  }

  window.addEventListener('merchant:refresh', load);
  await load();
}

await bootMerchantPage('Order detail', 'order', render);
