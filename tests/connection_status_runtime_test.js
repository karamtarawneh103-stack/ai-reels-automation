const fs = require('fs');
const vm = require('vm');
const assert = require('assert');
const app = fs.readFileSync('control_api/static/js/app.js', 'utf8');
const start = app.indexOf('const connectionStateLabels=');
const end = app.indexOf('function connectionMetaText', start);
assert.ok(start >= 0 && end > start, 'connection state mapping must exist');
const context = vm.createContext({ Date, Number });
vm.runInContext(app.slice(start, end), context, { filename: 'connection-state-mapping.js' });
const now = Date.now();
const fresh = new Date(now - 30_000).toISOString();
const stale = new Date(now - 16 * 60_000).toISOString();
const row = (overrides = {}) => ({
  connection_status: 'connected',
  last_verified_at: fresh,
  last_error_code: null,
  token_expires_at: null,
  ...overrides,
});
assert.equal(context.storedConnectionState(null), 'disconnected');
assert.equal(context.storedConnectionState(row({ connection_status: 'revoked' })), 'disconnected');
assert.equal(context.storedConnectionState(row({ connection_status: 'reauthorization_required' })), 'needs_reconnect');
assert.equal(context.storedConnectionState(row()), 'verified');
assert.equal(context.storedConnectionState(row({ last_verified_at: stale })), 'stale');
assert.equal(
  context.storedConnectionState(row({ token_expires_at: new Date(now - 20_000).toISOString() })),
  'needs_reconnect',
  'expired tokens must require reconnect even when stored status says connected',
);
const metaStart = app.indexOf('function connectionMetaText(');
const metaEnd = app.indexOf('function setPlatformConnectionState(', metaStart);
assert.ok(metaStart >= 0 && metaEnd > metaStart, 'connection metadata text must exist');
vm.runInContext(app.slice(metaStart, metaEnd), context, { filename: 'connection-meta-text.js' });
assert.equal(vm.runInContext('connectionStateLabels.stale', context), 'مرتبط — لم يُتحقق منه خلال آخر 15 دقيقة');
assert.match(
  context.connectionMetaText(row({ account_name: 'قناة تجريبية', last_verified_at: stale }), 'stale'),
  /قناة تجريبية · آخر تحقق: .+ · اضغط «تحقق الآن» للتأكد/,
  'stale metadata must show name, last check, and verify hint',
);
assert.equal(
  context.connectionMetaText(row({ last_verified_at: null }), 'stale'),
  'لم يُسجَّل تحقق بعد · اضغط «تحقق الآن» للتأكد',
);
assert.equal(
  context.storedConnectionState(row({ last_error_code: 'provider_permission_denied' })),
  'permission_missing',
);
assert.equal(context.storedConnectionState(row({ last_error_code: 'asset_not_found' })), 'asset_unavailable');
assert.equal(
  context.storedConnectionState(row({ token_expires_at: new Date(now + 20_000).toISOString() })),
  'needs_reconnect',
);
assert.equal(context.storedConnectionState(row({ last_error_code: 'unrecognized_error' })), 'stale');

const elements = new Map();
const makeElement = (id) => {
  const classes = new Set(id.startsWith('verify') ? ['secondary'] : []);
  return {
    id,
    textContent: id === 'connectFacebook' ? 'ربط الصفحة' : '',
    hidden: id.startsWith('connect'),
    disabled: false,
    dataset: {},
    classList: {
      toggle(cls, force) {
        const on = force === undefined ? !classes.has(cls) : Boolean(force);
        if (on) classes.add(cls);
        else classes.delete(cls);
        return on;
      },
      contains(cls) {
        return classes.has(cls);
      },
    },
  };
};
const getElement = (id) => {
  if (!elements.has(id)) elements.set(id, makeElement(id));
  return elements.get(id);
};
const uiContext = vm.createContext({
  $: getElement,
  connectionStateLabels: {
    verified: 'verified',
    stale: 'stale',
    needs_reconnect: 'needs_reconnect',
    permission_missing: 'permission_missing',
    asset_unavailable: 'asset_unavailable',
    temp_error: 'temp_error',
    disconnected: 'disconnected',
    pending: 'pending',
  },
  document: { querySelectorAll: () => [] },
  renderHomePlatformStatuses() {},
});
const uiStart = app.indexOf('function setPlatformConnectionState(');
const uiEnd = app.indexOf('function applyConnectionVerification(', uiStart);
assert.ok(uiStart >= 0 && uiEnd > uiStart, 'connection button state logic must exist');
vm.runInContext(app.slice(uiStart, uiEnd), uiContext, { filename: 'connection-button-state.js' });
for (const state of ['needs_reconnect', 'stale', 'permission_missing', 'asset_unavailable', 'temp_error']) {
  uiContext.setPlatformConnectionState('facebook', state, '');
  assert.equal(getElement('connectFacebook').hidden, false, `reconnect button must be visible for ${state}`);
  assert.equal(getElement('connectFacebook').textContent, 'إعادة الربط');
  assert.equal(
    getElement('verifyFacebook').classList.contains('secondary'),
    state !== 'stale',
    `verify button primary state for ${state}`,
  );
  assert.equal(
    getElement('connectFacebook').classList.contains('secondary'),
    state === 'stale',
    `connect button secondary state for ${state}`,
  );
}
uiContext.setPlatformConnectionState('facebook', 'disconnected', '');
assert.equal(getElement('connectFacebook').hidden, false);
assert.equal(getElement('connectFacebook').textContent, 'ربط الصفحة', 'disconnected keeps the original connect label');
for (const state of ['verified', 'pending']) {
  uiContext.setPlatformConnectionState('facebook', state, '');
  assert.equal(getElement('connectFacebook').hidden, true, `connect button stays hidden for ${state}`);
}
const lights = {
  youtube: { dataset: {}, textContent: '', title: '' },
  facebook: { dataset: {}, textContent: '', title: '' },
  instagram: { dataset: {}, textContent: '', title: '' },
};
context.$ = (id) =>
  id === 'accountLights' ? { querySelector: (sel) => lights[sel.match(/data-platform="([^"]+)"/)?.[1]] || null } : null;
context.renderAccountLights({
  youtube: row(),
  facebook: row({ last_verified_at: stale }),
  instagram: null,
});
assert.equal(lights.youtube.dataset.state, 'connected');
assert.equal(lights.youtube.textContent, 'YouTube · متصل');
assert.equal(lights.youtube.title, '');
assert.equal(lights.facebook.dataset.state, 'linked');
assert.equal(lights.facebook.textContent, 'Facebook · مرتبط');
assert.match(lights.facebook.title, /^آخر تحقق: .+/);
assert.equal(lights.instagram.dataset.state, 'missing');
assert.equal(lights.instagram.textContent, 'Instagram · غير مرتبط');
assert.equal(lights.instagram.title, '');
console.log('HT_STUDIO_CONNECTION_STATE_AND_RECONNECT_UI_RUNTIME_TESTS_OK');
