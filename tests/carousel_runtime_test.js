const assert = require('node:assert/strict');
const fs = require('node:fs');

const html = fs.readFileSync('control_api/dashboard.html', 'utf8');
const orbitalCss = fs.readFileSync('control_api/static/css/auth_orbital.css', 'utf8');
const appCss = fs.readFileSync('control_api/static/css/app.css', 'utf8');
const appJs = fs.readFileSync('control_api/static/js/app.js', 'utf8');

// 1. Three orbital platform cards and central hub inside .auth-ring.
assert.ok(html.includes('<div class="auth-orbital-wrap">'), 'auth-orbital-wrap must exist');
assert.ok(html.includes('<div class="auth-orbital">'), 'auth-orbital must exist');
assert.ok(html.includes('<div class="auth-ring">'), 'auth-ring must exist');

for (const [cls, asset, label] of [
  ['auth-orb-1', '/static/assets/auth-orbit-facebook.webp', 'فيسبوك'],
  ['auth-orb-2', '/static/assets/auth-orbit-instagram.webp', 'إنستغرام'],
  ['auth-orb-3', '/static/assets/auth-orbit-youtube.webp', 'يوتيوب'],
]) {
  assert.ok(html.includes(`class="auth-orb ${cls}"`), `missing ${cls}`);
  assert.ok(html.includes(`src="${asset}?v=2" alt="" width="384" height="216"`), `missing ${asset}?v=2 384x216`);
  assert.ok(html.includes(`<div class="auth-orb-title">${label}</div>`), `missing label ${label}`);
}

const expectedHub =
  '<div class="auth-hub"><span class="auth-hub-mark">HT</span><span class="auth-hub-name">STUDIO</span></div>';
assert.ok(html.includes(expectedHub), 'auth-hub must exist inside auth-ring');
assert.ok(
  html.includes('<p class="auth-showcase-caption">انشر على فيسبوك وإنستغرام ويوتيوب من مكان واحد</p>'),
  'auth-showcase-caption must exist',
);
assert.ok(
  html.includes('<strong dir="ltr"><span class="auth-title-sheen">HT STUDIO</span></strong>'),
  'auth-title-sheen heading must exist',
);
assert.ok(html.includes('<span>إبداعنا يبدأ حيث تنتهي الواقعية</span>'), 'Arabic tagline must exist');

// 2. Old slide markup and JS controller are removed.
assert.ok(!html.includes('data-auth-slide'), 'legacy auth slides must be removed from dashboard.html');
assert.ok(!html.includes('auth-slide-controls'), 'legacy slide controls must be removed from dashboard.html');
assert.ok(!appJs.includes('setAuthSlide'), 'legacy setAuthSlide controller must be removed from app.js');
assert.ok(!appJs.includes('authSlides'), 'legacy authSlides state must be removed from app.js');
assert.ok(!appCss.includes('.auth-slide'), 'legacy .auth-slide CSS rules must be removed from app.css');

// 3. Orbit never pauses on hover and stays active under prefers-reduced-motion (owner decision).
assert.ok(!/animation-play-state\s*:\s*paused/i.test(orbitalCss), 'auth_orbital.css must not pause orbit animation');
assert.ok(!/animation-play-state\s*:\s*paused/i.test(appCss), 'app.css must not pause orbit animation');
assert.ok(
  !/prefers-reduced-motion/i.test(orbitalCss),
  'auth_orbital.css must not disable auth orbital animations under prefers-reduced-motion',
);
assert.ok(
  !appCss.includes('backdrop-filter:blur(22px)'),
  '.auth-frame must not use heavy backdrop-filter:blur(22px) in app.css',
);
assert.ok(
  /\.auth-brand\s+strong\s+\.auth-title-sheen\s*\{[^}]*font-size\s*:\s*inherit/i.test(orbitalCss),
  '.auth-brand strong .auth-title-sheen must inherit font-size in auth_orbital.css',
);
assert.ok(
  /\.auth-frame\s*\{[^}]*flex\s*:\s*none/i.test(orbitalCss),
  '.auth-frame must set flex:none in auth_orbital.css',
);

// 4. CSP safety: no inline script/style blocks in dashboard.html and no inline style in #authView.
assert.ok(!/<script(?![^>]*\bsrc=)[^>]*>/i.test(html), 'dashboard.html must not contain inline scripts');
assert.ok(!/<style[\s>]/i.test(html), 'dashboard.html must not contain inline style blocks');
const authStart = html.indexOf('<section id="authView"');
const authEnd = html.indexOf('<div class="app-shell">', authStart);
assert.ok(authStart >= 0 && authEnd > authStart, 'authView section bounds must exist');
assert.ok(!/\sstyle="/i.test(html.slice(authStart, authEnd)), '#authView must not contain inline style attributes');

process.stdout.write('HT_STUDIO_AUTH_ORBITAL_TESTS_OK\n');
