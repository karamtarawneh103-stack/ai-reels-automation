const fs = require('fs');
const vm = require('vm');
const assert = require('assert');

const app = fs.readFileSync('control_api/static/js/app.js', 'utf8');
const start = app.indexOf('async function startOAuth(');
const end = app.indexOf('async function logout(', start);
assert.ok(start >= 0 && end > start, 'startOAuth must exist');

(async () => {
  const button = { disabled: false };
  const alerts = [];
  const context = vm.createContext({
    clearAlert() {},
    authSnapshot: () => 7,
    isCurrentAuthEpoch: epoch => epoch === 7,
    $: () => button,
    client: { auth: { getSession: async () => ({ data: null, error: new Error('session unavailable') }) } },
    alertBox: (...args) => alerts.push(args),
  });
  vm.runInContext(app.slice(start, end), context, { filename: 'start-oauth.js' });
  await context.startOAuth('facebook', 'connectFacebook');
  assert.equal(button.disabled, false, 'OAuth connect button must be re-enabled after session retrieval fails');
  assert.equal(alerts.length, 1, 'OAuth failure must show a visible error');
  assert.equal(alerts[0][0], 'dataError');
  assert.match(alerts[0][1], /session unavailable/);

  const disconnectButton = { disabled: false };
  const disconnectAlerts = [];
  const disconnectStart = app.indexOf('async function disconnectConnection(');
  const disconnectEnd = app.indexOf('function pauseOtherPlayers(', disconnectStart);
  assert.ok(disconnectStart >= 0 && disconnectEnd > disconnectStart, 'disconnectConnection must exist');
  const disconnectContext = vm.createContext({
    confirm: () => true,
    authSnapshot: () => 9,
    isCurrentAuthEpoch: epoch => epoch === 9,
    client: { auth: { getSession: async () => ({ data: null, error: new Error('session unavailable') }) } },
    alertBox: (...args) => disconnectAlerts.push(args),
  });
  vm.runInContext(app.slice(disconnectStart, disconnectEnd), disconnectContext, { filename: 'disconnect-connection.js' });
  await disconnectContext.disconnectConnection('connection-id', disconnectButton);
  assert.equal(disconnectButton.disabled, false, 'disconnect button must be re-enabled after session retrieval fails');
  assert.equal(disconnectAlerts.length, 1, 'disconnect failure must show a visible error');
  assert.equal(disconnectAlerts[0][0], 'dataError');
  assert.match(disconnectAlerts[0][1], /session unavailable/);
  process.stdout.write('HT_STUDIO_OAUTH_AND_DISCONNECT_FAILURE_RECOVERY_TESTS_OK\n');
})().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
