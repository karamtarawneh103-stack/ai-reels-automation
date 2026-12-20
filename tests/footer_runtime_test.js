const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

const source = fs.readFileSync('control_api/static/js/app.js', 'utf8');
const backStart = source.indexOf("const backToTop=$('backToTop'),siteFooter=$('contact');");
const backEndMarker = 'syncBackToTopFooterOffset();';
const backEnd = source.indexOf(backEndMarker, backStart) + backEndMarker.length;
assert.ok(backStart >= 0 && backEnd > backStart, 'back-to-top footer offset controller must exist');
const backSource = source.slice(backStart, backEnd);

const toastStart = source.indexOf('let copyToastTimer=null;');
const toastEnd = source.indexOf('function copyContactNumber', toastStart);
assert.ok(toastStart >= 0 && toastEnd > toastStart, 'copy toast helper must exist');
const toastSource = source.slice(toastStart, toastEnd);

function element(rect = { top: 0, bottom: 0, left: 0, right: 0, width: 0, height: 0 }) {
  const listeners = new Map(), classes = new Set(), props = new Map();
  return {
    textContent: '',
    style: {
      setProperty: (name, value) => props.set(name, value),
      removeProperty: name => props.delete(name),
    },
    classList: {
      add: name => classes.add(name),
      remove: (...names) => names.forEach(name => classes.delete(name)),
      contains: name => classes.has(name),
      toggle: (name, force) => { const next = force === undefined ? !classes.has(name) : !!force; if (next) classes.add(name); else classes.delete(name); return next; },
    },
    addEventListener: (name, callback) => listeners.set(name, callback),
    fire(name, event = {}) { return listeners.get(name)?.(event); },
    getBoundingClientRect: () => rect,
    setRect(next) { rect = next; },
    props,
  };
}

const backButton = element();
const footer = element({ top: 400, bottom: 900, left: 0, right: 1000, width: 1000, height: 500 });
const toast = element();
const elements = { backToTop: backButton, contact: footer, copyToast: toast };
let observerCallback = null, observed = null, timeoutCallback = null, timeoutDelay = null, scrolledTo = null;
const window = {
  innerHeight: 800, scrollY: 500,
  addEventListener(name, callback) { this.listeners ||= new Map(); this.listeners.set(name, callback); },
  setTimeout(callback, delay) { timeoutCallback = callback; timeoutDelay = delay; return 77; },
  clearTimeout() {},
  scrollTo(options) { scrolledTo = options; },
  IntersectionObserver: class { constructor(callback) { observerCallback = callback; } observe(target) { observed = target; } },
};
const context = vm.createContext({
  window, navigator: {}, document: {}, $: id => elements[id],
  setTimeout: window.setTimeout, clearTimeout: window.clearTimeout,
});
vm.runInContext(backSource, context, { filename: 'back-to-top.js' });
assert.equal(observed, footer, 'footer observer is attached');
assert.equal(backButton.classList.contains('near-footer'), true);
assert.equal(backButton.classList.contains('near-footer-hidden'), false);
assert.equal(backButton.props.get('--footer-visible-height'), '400px');

footer.setRect({ top: 30, bottom: 900, left: 0, right: 1000, width: 1000, height: 870 });
observerCallback();
assert.equal(backButton.classList.contains('near-footer-hidden'), true, 'button hides when no safe space remains above footer');

footer.setRect({ top: 900, bottom: 1200, left: 0, right: 1000, width: 1000, height: 300 });
observerCallback();
assert.equal(backButton.classList.contains('near-footer'), false);
assert.equal(backButton.props.has('--footer-visible-height'), false);

footer.setRect({ top: 400, bottom: 900, left: 0, right: 1000, width: 1000, height: 500 });
window.listeners.get('scroll')();
assert.equal(backButton.classList.contains('visible'), true);
assert.equal(backButton.classList.contains('near-footer'), true);
backButton.fire('click');
assert.equal(scrolledTo.top, 0);

vm.runInContext(toastSource, context, { filename: 'copy-toast.js' });
context.showCopyToast('تم نسخ الرقم');
assert.equal(toast.textContent, 'تم نسخ الرقم');
assert.equal(timeoutDelay, 2400, 'toast is temporary');
timeoutCallback();
assert.equal(toast.textContent, '');

process.stdout.write('HT_STUDIO_FOOTER_RUNTIME_NO_OVERLAP_TOAST_TESTS_OK\n');
