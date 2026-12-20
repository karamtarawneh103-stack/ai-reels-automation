const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

const source = fs.readFileSync('control_api/static/js/app.js', 'utf8');
const start = source.indexOf("const authSlides=[...document.querySelectorAll('[data-auth-slide]')");
const endMarker = 'startAuthSlideTimer();';
const end = source.indexOf(endMarker, start) + endMarker.length;
assert.ok(start >= 0 && end > start, 'carousel controller block must exist');
const carouselSource = source.slice(start, end);

function makeElement(dataset = {}) {
  const listeners = new Map(), classes = new Set();
  return {
    dataset, attributes: {},
    classList: {
      add: name => classes.add(name),
      remove: name => classes.delete(name),
      contains: name => classes.has(name),
      toggle: (name, force) => { const next = force === undefined ? !classes.has(name) : !!force; if (next) classes.add(name); else classes.delete(name); return next; },
    },
    addEventListener: (name, callback) => listeners.set(name, callback),
    fire(name, event = {}) { return listeners.get(name)?.({ relatedTarget: null, ...event }); },
    setAttribute(name, value) { this.attributes[name] = String(value); },
    contains(node) { return node === this || node?.insideShowcase === true; },
  };
}

const slides = ['youtube', 'facebook', 'instagram'].map(name => makeElement({ authSlide: name }));
const dots = ['youtube', 'facebook', 'instagram'].map(name => makeElement({ authGo: name }));
const prev = makeElement(), next = makeElement(), showcase = makeElement();
const body = makeElement();
let reducedListener = null, mutationCallback = null, nextTimerId = 0;
const timers = new Map(), cleared = [];
const reducedMotion = { matches: false, addEventListener: (_name, callback) => { reducedListener = callback; } };
class FakeMutationObserver { constructor(callback) { mutationCallback = callback; } observe() {} }
const document = {
  body,
  querySelectorAll(selector) { return selector === '[data-auth-slide]' ? slides : selector === '[data-auth-go]' ? dots : []; },
  querySelector(selector) { return ({ '[data-auth-prev]': prev, '[data-auth-next]': next, '.auth-showcase': showcase })[selector] || null; },
};
const window = {
  matchMedia: () => reducedMotion,
  setInterval(callback, ms) { const id = ++nextTimerId; timers.set(id, { callback, ms }); return id; },
  clearInterval(id) { cleared.push(id); timers.delete(id); },
  MutationObserver: FakeMutationObserver,
};
const context = vm.createContext({ document, window });
vm.runInContext(carouselSource, context, { filename: 'auth-carousel.js' });

function activeIndex() { return slides.findIndex(slide => slide.classList.contains('active')); }
function timerCount() { return timers.size; }

assert.equal(activeIndex(), 0, 'YouTube is the initial slide');
assert.equal(slides[1].attributes['aria-hidden'], 'true');
assert.equal(dots[0].attributes['aria-current'], 'true');
assert.equal(dots[0].attributes['aria-pressed'], 'true');
assert.equal(timerCount(), 1, 'autoplay starts when motion is allowed');

showcase.fire('mouseenter');
assert.equal(timerCount(), 0, 'hover pauses autoplay');
showcase.fire('mouseleave');
assert.equal(timerCount(), 1, 'leaving hover resumes autoplay');

showcase.fire('focusin');
assert.equal(timerCount(), 0, 'keyboard focus pauses autoplay');
showcase.fire('focusout', { relatedTarget: { insideShowcase: true } });
assert.equal(timerCount(), 0, 'moving focus inside carousel keeps autoplay paused');
showcase.fire('focusout', { relatedTarget: null });
assert.equal(timerCount(), 1, 'leaving carousel focus resumes autoplay');

dots[2].fire('click');
assert.equal(activeIndex(), 2, 'pagination selects Instagram');
assert.equal(dots[2].attributes['aria-current'], 'true');
next.fire('click');
assert.equal(activeIndex(), 0, 'next arrow wraps to first slide');
prev.fire('click');
assert.equal(activeIndex(), 2, 'previous arrow wraps to last slide');

reducedMotion.matches = true;
reducedListener();
assert.equal(timerCount(), 0, 'reduced-motion disables autoplay');
reducedMotion.matches = false;
reducedListener();
assert.equal(timerCount(), 1, 'autoplay can resume when reduced-motion is disabled');

body.classList.add('authenticated');
mutationCallback();
assert.equal(timerCount(), 0, 'authentication stops the carousel timer');
body.classList.remove('authenticated');
mutationCallback();
assert.equal(timerCount(), 1, 'returning to login restarts the timer');

process.stdout.write('HT_STUDIO_CAROUSEL_RUNTIME_ACCESSIBILITY_TESTS_OK\n');
