const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

const appSource = fs.readFileSync('control_api/static/js/app.js', 'utf8');

function makeElement(id) {
  const listeners = new Map();
  const classes = new Set();
  return {
    id, value: '', textContent: '', innerHTML: '', disabled: false, type: 'password', style: { setProperty() {}, removeProperty() {} }, dataset: {}, attributes: {},
    classList: {
      add: (...names) => names.forEach(name => classes.add(name)),
      remove: (...names) => names.forEach(name => classes.delete(name)),
      contains: name => classes.has(name),
      toggle: (name, force) => { const next = force === undefined ? !classes.has(name) : !!force; if (next) classes.add(name); else classes.delete(name); return next; },
    },
    addEventListener: (name, callback) => listeners.set(name, callback),
    async fire(name, event = {}) { return listeners.get(name)?.({ key: '', target: this, ...event }); },
    setAttribute(name, value) { this.attributes[name] = value; },
    removeAttribute(name) { delete this.attributes[name]; },
    appendChild() {}, replaceChildren() {}, querySelectorAll: () => [], focus() {}, pause() {}, load() {}, remove() {}, select() {}, getBoundingClientRect() { return { top: 0, bottom: 0, left: 0, right: 0, width: 0, height: 0 }; },
  };
}

async function harness({ hash = '', session = null, signIn = null, resetError = null } = {}) {
  const elements = new Map();
  const getElementById = id => { if (!elements.has(id)) elements.set(id, makeElement(id)); return elements.get(id); };
  const composerCalls = [], workflowCalls = [], tokenUpdates = [], fetchCalls = [];
  let authListener = null, signOutOptions = null; const sessionStore = new Map(), historyUpdates = [], resetCalls = [];
  const client = { auth: {
    getSession: async () => ({ data: { session }, error: null }),
    onAuthStateChange: callback => { authListener = callback; return { data: { subscription: { unsubscribe() {} } } }; },
    signInWithPassword: signIn || (async () => ({ data: { session: null }, error: new Error('not configured') })),
    signOut: async options => { signOutOptions = options; authListener?.('SIGNED_OUT', null); return { error: null }; },
    resetPasswordForEmail: async (...args) => { resetCalls.push(args); return { error: resetError }; },
    updateUser: async () => ({ data: { user: { id: 'owner-A' } }, error: null }),
  }, storage: { from: () => ({ uploadToSignedUrl: async () => ({}) }) } };
  const window = {
    supabase: { createClient: () => client },
    location: { search: '', hash, origin: 'https://ht-studio.test', pathname: '/', href: 'https://ht-studio.test/' + hash }, innerHeight: 844,
    matchMedia: () => ({ matches: false }), addEventListener() {}, scrollTo() {},
    setTimeout: () => 1, setInterval: () => 1, clearInterval() {},
    HTStudioComposer: { init() {}, setUser: (...args) => composerCalls.push(args), updateAccessToken: token => tokenUpdates.push(token) },
    HTStudioWorkflow: { init() {}, setUser: (...args) => workflowCalls.push(args) },
  };
  const document = {
    body: makeElement('body'), head: { appendChild() {} },
    getElementById,
    querySelector: () => null,
    querySelectorAll: () => [],
    createElement: tag => makeElement(tag),
  };
  const history = { replaceState(_state, _title, nextUrl) { historyUpdates.push(nextUrl); const parsed = new URL(nextUrl, window.location.origin); Object.assign(window.location, { pathname: parsed.pathname, search: parsed.search, hash: parsed.hash, href: parsed.href }); } };
  const sessionStorage = { getItem: key => sessionStore.has(key) ? sessionStore.get(key) : null, setItem: (key, value) => sessionStore.set(key, String(value)), removeItem: key => sessionStore.delete(key) };
  const sandbox = {
    window, document, location: window.location, history, sessionStorage, URL, URLSearchParams,
    Intl, Date, Math, Object, String, Number, Array, Promise, Error, TypeError, Map, Set,
    encodeURIComponent, decodeURIComponent, setTimeout: window.setTimeout, clearTimeout() {},
    setInterval: window.setInterval, clearInterval: window.clearInterval, fetch: async (...args) => { fetchCalls.push(args); return { ok: true, status: 200, json: async () => ({}) }; },
    navigator: {}, console,
  };
  vm.runInNewContext(appSource, sandbox, { filename: 'app.js' });
  await Promise.resolve(); await Promise.resolve();
  return { window, document, elements, client, composerCalls, workflowCalls, tokenUpdates, fetchCalls, sessionStore, historyUpdates, resetCalls, get authListener() { return authListener; }, get signOutOptions() { return signOutOptions; } };
}

function testWorkspaceRouterIgnoresAuthCallbackHashes() {
  const start = appSource.indexOf("const workspaceIds=new Set(");
  const end = appSource.indexOf("function activateWorkspace", start);
  assert.ok(start >= 0 && end > start, 'workspace hash guard must exist before route activation');
  const sandbox = vm.createContext({ Set, String, RegExp });
  vm.runInContext(appSource.slice(start, end), sandbox, { filename: 'workspace-hash-guard.js' });
  assert.equal(sandbox.workspaceFromHash('#dashboard'), 'dashboard');
  assert.equal(sandbox.workspaceFromHash('#studio'), 'studio');
  assert.equal(sandbox.workspaceFromHash('#access_token=secret&type=recovery'), 'dashboard');
  assert.equal(sandbox.workspaceFromHash('#type=recovery'), 'dashboard');
  assert.equal(sandbox.workspaceFromHash('#error=access_denied&error_description=denied'), 'dashboard');
  assert.equal(sandbox.isAuthCallbackHash('#refresh_token=secret&type=recovery'), true);
  assert.equal(sandbox.isAuthCallbackHash('#type=recovery'), true);
  assert.equal(sandbox.isAuthCallbackHash('#queue'), false);
}

async function testRecoveryGuardWinsOverRestoredSession() {
  const session = { user: { id: 'owner-A', email: 'owner@example.test' }, access_token: 'recovery-token' };
  const h = await harness({ hash: '#access_token=recovery-token&type=recovery', session });
  assert.equal(h.window.HTStudioAuthStatus().state, 'recovery');
  assert.equal(h.window.HTStudioAuthStatus().recoveryGuard, true);
  assert.equal(h.document.getElementById('authRecovery').classList.contains('hidden'), false);
  assert.equal(h.document.getElementById('authLoginMount').classList.contains('hidden'), true);
  assert.equal(h.composerCalls.some(call => call[0] === 'owner-A'), false);
  assert.equal(h.fetchCalls.length, 0, 'no protected API request may run in recovery state');
  h.authListener('PASSWORD_RECOVERY', session);
  assert.equal(h.sessionStore.get('ht_studio_recovery_pending'), '1');
  assert.equal(h.window.location.hash, '', 'recovery token fragment is removed only after PASSWORD_RECOVERY event');
  h.document.getElementById('newPassword').value = 'new-secure-password';
  await h.document.getElementById('saveNewPassword').fire('click');
  assert.equal(h.window.HTStudioAuthStatus().state, 'authenticated');
  assert.equal(h.window.HTStudioAuthStatus().recoveryGuard, false);
  assert.equal(h.sessionStore.has('ht_studio_recovery_pending'), false);
}

async function testLogoutClearsPendingRecoveryMarker() {
  const session = { user: { id: 'owner-A' }, access_token: 'recovery-token' };
  const h = await harness({ hash: '#access_token=recovery-token&type=recovery', session });
  h.authListener('PASSWORD_RECOVERY', session);
  assert.equal(h.sessionStore.get('ht_studio_recovery_pending'), '1');
  await h.document.getElementById('logoutBtn').fire('click');
  assert.equal(h.window.HTStudioAuthStatus().recoveryGuard, false);
  assert.equal(h.sessionStore.has('ht_studio_recovery_pending'), false);
  assert.equal(h.signOutOptions?.scope, 'local');
}

async function testSessionRestoreAndTokenRefresh() {
  const session = { user: { id: 'owner-A', email: 'owner@example.test' }, access_token: 'token-1' };
  const h = await harness({ session });
  assert.equal(h.window.HTStudioAuthStatus().state, 'authenticated');
  assert.equal(h.composerCalls.some(call => call[0] === 'owner-A' && call[1] === 'token-1'), true);
  h.authListener('TOKEN_REFRESHED', { user: session.user, access_token: 'token-2' });
  assert.equal(h.tokenUpdates.at(-1), 'token-2');
}

async function testLogoutInvalidatesEpochAndClearsSensitiveUi() {
  const session = { user: { id: 'owner-A', email: 'owner@example.test' }, access_token: 'token-1' };
  const h = await harness({ session });
  const before = h.window.HTStudioAuthStatus().epoch;
  h.document.getElementById('email').value = 'owner@example.test';
  h.document.getElementById('password').value = 'secret-password';
  h.document.getElementById('password').type = 'text';
  h.document.getElementById('contentItems').innerHTML = 'private previous-user content';
  await h.document.getElementById('logoutBtn').fire('click');
  assert.ok(h.window.HTStudioAuthStatus().epoch > before);
  assert.equal(h.window.HTStudioAuthStatus().state, 'unauthenticated');
  assert.equal(h.document.getElementById('email').value, '');
  assert.equal(h.document.getElementById('password').value, '');
  assert.equal(h.document.getElementById('password').type, 'password');
  assert.match(h.document.getElementById('contentItems').innerHTML, /سجّل الدخول/);
  assert.equal(h.signOutOptions?.scope, 'local', 'normal logout revokes only the current session');
  assert.equal(h.composerCalls.at(-1)[0], null);
  assert.equal(h.workflowCalls.at(-1)[0], null);
}

async function testSidebarLogoutUsesSameSessionTeardown() {
  const session = { user: { id: 'owner-A', email: 'owner@example.test' }, access_token: 'token-1' };
  const h = await harness({ session });
  await h.document.getElementById('logoutSidebarBtn').fire('click');
  assert.equal(h.window.HTStudioAuthStatus().state, 'unauthenticated');
  assert.equal(h.signOutOptions?.scope, 'local');
  assert.equal(h.composerCalls.at(-1)[0], null);
}

async function testLateLoginResponseCannotRestoreDashboardAfterSignOut() {
  let resolveLogin;
  const h = await harness({ signIn: () => new Promise(resolve => { resolveLogin = resolve; }) });
  h.document.getElementById('email').value = 'owner@example.test';
  h.document.getElementById('password').value = 'secret-password';
  const pending = h.document.getElementById('loginBtn').fire('click');
  h.authListener('SIGNED_OUT', null);
  resolveLogin({ data: { session: { user: { id: 'owner-A', email: 'owner@example.test' }, access_token: 'late-token' } }, error: null });
  await pending;
  assert.equal(h.window.HTStudioAuthStatus().state, 'unauthenticated');
  assert.equal(h.composerCalls.some(call => call[0] === 'owner-A'), false);
  assert.equal(h.fetchCalls.length, 0, 'no protected API request may run in recovery state');
}

async function testPasswordResetMessageIsNeutralOnProviderError() {
  const h = await harness({ resetError: new Error('provider-specific account error') });
  h.document.getElementById('email').value = 'owner@example.test';
  await h.document.getElementById('forgotPassword').fire('click');
  assert.equal(h.document.getElementById('loginError').textContent, 'إذا كان البريد مسجلاً، فستصلك رسالة تتضمن رابط استعادة كلمة المرور.');
  assert.equal(h.document.getElementById('forgotPassword').disabled, true);
  assert.equal(h.resetCalls.length, 1);
}

async function testInvalidResetEmailDoesNotStartCooldown() {
  const h = await harness();
  h.document.getElementById('email').value = 'not-an-email';
  await h.document.getElementById('forgotPassword').fire('click');
  assert.equal(h.resetCalls.length, 0);
  assert.equal(h.document.getElementById('forgotPassword').disabled, false);
  assert.match(h.document.getElementById('loginError').textContent, /بريداً إلكترونياً صحيحاً/);
}

async function testLoginSubmissionHidesPassword() {
  const h = await harness();
  h.document.getElementById('password').value = 'secret';
  h.document.getElementById('password').type = 'text';
  h.document.getElementById('passwordToggle').setAttribute('aria-pressed', 'true');
  await h.document.getElementById('loginBtn').fire('click');
  assert.equal(h.document.getElementById('password').type, 'password');
  assert.equal(h.document.getElementById('passwordToggle').attributes['aria-pressed'], 'false');
}

(async () => {
  testWorkspaceRouterIgnoresAuthCallbackHashes();
  await testRecoveryGuardWinsOverRestoredSession();
  await testLogoutClearsPendingRecoveryMarker();
  await testSessionRestoreAndTokenRefresh();
  await testLogoutInvalidatesEpochAndClearsSensitiveUi();
  await testSidebarLogoutUsesSameSessionTeardown();
  await testLateLoginResponseCannotRestoreDashboardAfterSignOut();
  await testPasswordResetMessageIsNeutralOnProviderError();
  await testInvalidResetEmailDoesNotStartCooldown();
  await testLoginSubmissionHidesPassword();
  process.stdout.write('HT_STUDIO_AUTH_RUNTIME_RECOVERY_EPOCH_LOGOUT_TESTS_OK\n');
})().catch(error => { process.stderr.write(String(error.stack || error)); process.exitCode = 1; });
