import { merchantRequest as request } from '/static/shared/js/merchant/api.js';

export const API = '/api/merchant';
export const STATUS_LABELS = {
  placed: 'New', sent: 'Sent to warehouse', pending: 'At warehouse', assigned: 'Assigned',
  out_for_delivery: 'Out for delivery', delivered: 'Delivered', attempt_failed: 'Attempt failed',
  returned: 'Returned', cancelled: 'Cancelled',
};

export function node(tag, text = '', className = '') {
  const item = document.createElement(tag);
  if (text !== undefined && text !== null) item.textContent = String(text);
  if (className) item.className = className;
  return item;
}

export function button(label, className = 'button button-secondary') {
  const item = node('button', label, className); item.type = 'button'; return item;
}

export function showMessage(container, title, message, { error = false, retry } = {}) {
  container.replaceChildren();
  const panel = node('div', '', `merchant-state-panel${error ? ' is-error' : ''}`);
  panel.setAttribute('role', error ? 'alert' : 'status');
  panel.append(node('strong', title), node('p', message));
  if (retry) {
    const action = button('Try again'); action.addEventListener('click', retry); panel.append(action);
  }
  container.append(panel);
}

export function showToast(message, tone = 'success') {
  const region = document.getElementById('merchant-toast');
  if (!region) return;
  region.replaceChildren();
  const item = node('div', message, `merchant-toast ${tone}`);
  item.setAttribute('role', tone === 'error' ? 'alert' : 'status');
  region.append(item);
  window.setTimeout(() => item.remove(), 5000);
}

function staticShell() {
  return `
    <div id="merchant-bootstrap" class="bootstrap-screen"><section class="bootstrap-card">
      <div class="brand-mark" aria-hidden="true">L</div><h1>Loading merchant portal</h1><p class="muted">Resolving your company access.</p>
    </section></div>
    <main id="merchant-special-state" class="access-denied" hidden></main>
    <div id="merchant-shell" class="admin-shell" hidden>
      <aside class="sidebar" aria-label="Merchant navigation">
        <a class="brand" href="/merchant"><span class="brand-mark" aria-hidden="true">L</span><span class="brand-copy"><strong>LOGIPULSE</strong><small>MERCHANT PORTAL</small></span></a>
        <div class="nav-heading">FULFILMENT</div>
        <nav class="primary-nav" aria-label="Primary">
          <a class="nav-link" href="/merchant">Dashboard</a><a class="nav-link" href="/merchant/orders">Orders</a>
          <a class="nav-link" href="/merchant/notifications">Notifications <span id="merchant-unread-badge" class="merchant-badge" aria-label="Unread notifications"></span></a>
          <a class="nav-link" href="/merchant/team">Team</a><a class="nav-link" href="/merchant/company">Company</a>
        </nav>
        <section class="sidebar-footer" aria-label="Signed-in merchant user">
          <div class="account-avatar" id="merchant-avatar" aria-hidden="true">M</div>
          <div class="account-copy"><strong id="merchant-account-name"></strong><span id="merchant-account-company"></span></div>
          <button id="merchant-sign-out" class="icon-button logout-button" type="button" aria-label="Sign out" title="Sign out">↗</button>
        </section>
      </aside>
      <div class="admin-content"><header class="topbar"><div class="topbar-title"><p class="eyebrow" id="merchant-company-eyebrow"></p><h1 id="merchant-page-title"></h1></div>
        <div class="topbar-actions"><span id="merchant-refresh-meta" class="refresh-meta"></span><button id="merchant-refresh" class="button button-secondary" type="button">Refresh</button></div>
      </header><main id="merchant-page-content" class="page-content" aria-busy="false"></main>
      <div id="merchant-toast" class="toast-region" aria-live="polite" aria-atomic="true"></div></div>
    </div>`;
}

function signOutButton(buttonElement) {
  buttonElement.addEventListener('click', async () => {
    buttonElement.disabled = true;
    try { await request('/auth/logout', { method: 'POST', body: '{}' }); window.location.assign('/login'); }
    catch (error) { buttonElement.disabled = false; showToast(error.message, 'error'); }
  });
}

function renderSpecialState(root, title, message, withSignout) {
  root.replaceChildren();
  const card = node('section', '', 'bootstrap-card');
  card.append(node('div', 'L', 'brand-mark'), node('h1', title), node('p', message, 'muted'));
  if (withSignout) {
    const signout = button('Sign out', 'button button-primary'); signOutButton(signout); card.append(signout);
  }
  root.append(card); root.hidden = false;
}

export async function bootMerchantPage(title, pageName, render) {
  const root = document.getElementById('app');
  root.innerHTML = staticShell();
  const bootstrap = document.getElementById('merchant-bootstrap');
  const special = document.getElementById('merchant-special-state');
  let me;
  try { me = await request(`${API}/me`); }
  catch (error) {
    bootstrap.hidden = true;
    if (error.status === 403 && error.code === 'MERCHANT_INACTIVE') {
      renderSpecialState(special, 'Company account inactive', 'This company account is inactive. Contact platform support for help.', true); return;
    }
    if (error.status === 403 && error.code === 'NOT_A_MERCHANT_USER') {
      renderSpecialState(special, 'Merchant access is being set up', 'This account is not linked to an active merchant company yet.', true); return;
    }
    renderSpecialState(special, 'Merchant portal unavailable', error.message || 'Try again in a moment.', false);
    const retry = button('Try again', 'button button-primary'); retry.addEventListener('click', () => window.location.reload()); special.firstElementChild.append(retry);
    return;
  }

  bootstrap.hidden = true;
  const shell = document.getElementById('merchant-shell'); shell.hidden = false;
  document.getElementById('merchant-account-name').textContent = me.user.full_name;
  document.getElementById('merchant-account-company').textContent = `${me.merchant.name} · ${me.member_role}`;
  document.getElementById('merchant-avatar').textContent = (me.user.full_name || 'M').trim().charAt(0).toUpperCase();
  document.getElementById('merchant-company-eyebrow').textContent = me.merchant.name;
  document.getElementById('merchant-page-title').textContent = title;
  const activePath = pageName === 'dashboard' ? '/merchant'
    : pageName === 'order' || pageName === 'labels' ? '/merchant/orders' : window.location.pathname;
  const activeLink = [...document.querySelectorAll('.primary-nav a')].find((link) => link.pathname === activePath);
  activeLink?.setAttribute('aria-current', 'page');
  signOutButton(document.getElementById('merchant-sign-out'));
  document.getElementById('merchant-refresh').addEventListener('click', () => window.dispatchEvent(new Event('merchant:refresh')));
  const refreshMeta = document.getElementById('merchant-refresh-meta');
  const refreshTime = () => { refreshMeta.textContent = `Updated ${new Intl.DateTimeFormat(undefined, {hour:'numeric',minute:'2-digit'}).format(new Date())}`; };
  let pollHandle = null;
  const refreshBadge = async () => {
    if (document.hidden) return;
    try {
      const { count } = await request(`${API}/notifications/unread-count`);
      document.getElementById('merchant-unread-badge').textContent = count ? String(count) : '';
      refreshTime();
    } catch (error) { showToast(error.message, 'error'); }
  };
  const startPolling = () => { if (pollHandle === null) { refreshBadge(); pollHandle = window.setInterval(refreshBadge, 30000); } };
  const stopPolling = () => { if (pollHandle !== null) { window.clearInterval(pollHandle); pollHandle = null; } };
  document.addEventListener('visibilitychange', () => document.hidden ? stopPolling() : startPolling());
  startPolling();
  const content = document.getElementById('merchant-page-content');
  content.setAttribute('aria-busy', 'true');
  try { await render(content, me); }
  catch (error) { showMessage(content, 'This page could not be loaded', error.message, {error: true, retry: () => window.location.reload()}); }
  finally { content.setAttribute('aria-busy', 'false'); }
}
