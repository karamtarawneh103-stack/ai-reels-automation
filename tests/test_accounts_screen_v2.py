from __future__ import annotations

import json
import pathlib
import subprocess
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
ACCOUNTS_JS = ROOT / "control_api" / "static" / "js" / "accounts_screen_v2.js"


class TestAccountsScreenV2Count(unittest.TestCase):
    def test_counts_by_verified_data_state_and_updates_via_mutation_observer(self) -> None:
        script = r"""
const assert = require('node:assert/strict');
const accounts = require(process.argv[1]);

const observers = [];
global.MutationObserver = class FakeMutationObserver {
  constructor(callback) {
    this.callback = callback;
    this.observed = [];
    observers.push(this);
  }
  observe(target, options) {
    this.observed.push({ target, options });
  }
  disconnect() {}
  trigger() {
    this.callback([], this);
  }
};

function makeClassList() {
  const set = new Set();
  return {
    toggle(name, force) {
      if (force === undefined) {
        if (set.has(name)) {
          set.delete(name);
          return false;
        }
        set.add(name);
        return true;
      }
      if (force) set.add(name);
      else set.delete(name);
      return Boolean(force);
    },
    contains(name) {
      return set.has(name);
    },
  };
}

function makeElement(id, tag = 'div') {
  const attrs = new Map();
  const children = [];
  return {
    id,
    tagName: tag.toUpperCase(),
    className: '',
    textContent: '',
    classList: makeClassList(),
    children,
    setAttribute(name, value) {
      attrs.set(name, String(value));
    },
    getAttribute(name) {
      return attrs.has(name) ? attrs.get(name) : null;
    },
    appendChild(child) {
      children.push(child);
      return child;
    },
    prepend(child) {
      children.unshift(child);
      return child;
    },
    addEventListener() {},
    querySelectorAll() {
      return [];
    },
  };
}

const byId = new Map();
const accountsSection = makeElement('accounts', 'section');
byId.set('accounts', accountsSection);

for (const statusId of accounts.STATUS_IDS) {
  const el = makeElement(statusId, 'strong');
  // Misleading display text containing "متصل" must NOT be counted when data-state is not verified.
  el.textContent = 'متصل';
  el.setAttribute('data-state', 'loading');
  byId.set(statusId, el);
}

const doc = {
  getElementById(id) {
    return byId.get(id) || null;
  },
  createElement(tag) {
    const el = makeElement('', tag);
    return new Proxy(el, {
      set(target, prop, value) {
        target[prop] = value;
        if (prop === 'id' && value) {
          byId.set(value, target);
        }
        return true;
      },
    });
  },
};

accounts.mountAccountsToolbar(doc);
const badge = doc.getElementById('accountsConnectionBadge');
assert.ok(badge, 'accountsConnectionBadge must be mounted');
assert.equal(accounts.countConnected(doc), 0);
assert.equal(badge.textContent, 'الحسابات المرتبطة: 0 من 3');
assert.equal(badge.classList.contains('is-warn'), false);
assert.equal(badge.classList.contains('is-ok'), false);
assert.equal(observers.length, 1, 'MutationObserver must be registered on status elements');
assert.equal(observers[0].observed.length, 3);
for (const entry of observers[0].observed) {
  assert.deepEqual(entry.options, { attributes: true, attributeFilter: ['data-state'] });
}

// Transition all three elements to data-state="verified" with non-matching display text.
const labels = ['مرتبط — تم التحقق', 'غير متصل', 'حالة أخرى'];
accounts.STATUS_IDS.forEach((statusId, index) => {
  const el = doc.getElementById(statusId);
  el.textContent = labels[index];
  el.setAttribute('data-state', 'verified');
});
observers[0].trigger();

assert.equal(accounts.countConnected(doc), 3);
assert.equal(badge.textContent, 'الحسابات المرتبطة: 3 من 3');
assert.equal(badge.classList.contains('is-ok'), true);
assert.equal(badge.classList.contains('is-warn'), false);

// Stale linked accounts stay calm (counted as linked, no warning class).
for (const statusId of accounts.STATUS_IDS) {
  doc.getElementById(statusId).setAttribute('data-state', 'stale');
}
observers[0].trigger();

assert.equal(accounts.countConnected(doc), 3);
assert.equal(badge.textContent, 'الحسابات المرتبطة: 3 من 3');
assert.equal(badge.classList.contains('is-ok'), true);
assert.equal(badge.classList.contains('is-warn'), false);

// Changing text to "متصل" while clearing data-state must drop count back to 0.
for (const statusId of accounts.STATUS_IDS) {
  const el = doc.getElementById(statusId);
  el.textContent = 'متصل';
  el.setAttribute('data-state', 'disconnected');
}
observers[0].trigger();

assert.equal(accounts.countConnected(doc), 0);
assert.equal(badge.textContent, 'الحسابات المرتبطة: 0 من 3');
assert.equal(badge.classList.contains('is-warn'), true);

process.stdout.write(JSON.stringify({ ok: true }));
"""
        proc = subprocess.run(
            ["node", "-e", script, str(ACCOUNTS_JS)],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, f"Node test failed:\nSTDOUT: {proc.stdout}\nSTDERR: {proc.stderr}")
        self.assertEqual(json.loads(proc.stdout), {"ok": True})


if __name__ == "__main__":
    unittest.main()
