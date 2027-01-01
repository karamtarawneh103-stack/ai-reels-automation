/* global module, MutationObserver */
/* HT STUDIO Phase 1.5 — Accounts & Settings screen (#accounts) reactive connection count badge. */
(function initAccountsScreenV2() {
  const STATUS_IDS = Object.freeze(['homeYoutubeStatus', 'homeFacebookStatus', 'homeInstagramStatus']);

  function readElementState(el) {
    if (!el) {
      return '';
    }
    let raw = '';
    if (typeof el.getAttribute === 'function') {
      raw = String(el.getAttribute('data-state') || '');
    } else if (el.dataset && typeof el.dataset.state === 'string') {
      raw = el.dataset.state;
    }
    return raw.trim().toLowerCase();
  }

  const LINKED_STATES = Object.freeze(['verified', 'stale']);
  const ATTENTION_STATES = Object.freeze([
    'needs_reconnect',
    'permission_missing',
    'asset_unavailable',
    'temp_error',
    'disconnected',
  ]);

  function countConnected(doc) {
    let connected = 0;
    STATUS_IDS.forEach((id) => {
      const el = doc.getElementById(id);
      if (LINKED_STATES.includes(readElementState(el))) {
        connected += 1;
      }
    });
    return connected;
  }

  function hasAttentionState(doc) {
    return STATUS_IDS.some((id) => {
      const el = doc.getElementById(id);
      return ATTENTION_STATES.includes(readElementState(el));
    });
  }

  function updateConnectionBadge(doc, badge) {
    if (!badge) {
      return;
    }
    const connected = countConnected(doc);
    const total = STATUS_IDS.length;
    const attention = hasAttentionState(doc);
    badge.textContent = 'الحسابات المرتبطة: ' + connected + ' من ' + total;
    badge.classList.toggle('is-ok', connected === total && !attention);
    badge.classList.toggle('is-warn', attention);
  }

  function observeConnectionStates(doc, badge, ObserverCtor) {
    const Observer = ObserverCtor || (typeof MutationObserver === 'function' ? MutationObserver : null);
    if (!Observer || !doc || !badge) {
      return null;
    }
    const observer = new Observer(() => {
      updateConnectionBadge(doc, badge);
    });
    STATUS_IDS.forEach((id) => {
      const el = doc.getElementById(id);
      if (el) {
        observer.observe(el, { attributes: true, attributeFilter: ['data-state'] });
      }
    });
    return observer;
  }

  function mountAccountsToolbar(doc) {
    const accounts = doc.getElementById('accounts');
    if (!accounts) {
      return null;
    }
    const existing = doc.getElementById('accountsScreenToolbar');
    if (existing) {
      return existing;
    }

    const toolbar = doc.createElement('div');
    toolbar.id = 'accountsScreenToolbar';
    toolbar.className = 'ht-accounts-toolbar';
    toolbar.setAttribute('role', 'region');
    toolbar.setAttribute('aria-label', 'ملخص حالة الحسابات المتصلة');

    const badge = doc.createElement('div');
    badge.id = 'accountsConnectionBadge';
    badge.className = 'ht-accounts-status-badge';
    badge.setAttribute('aria-live', 'polite');

    updateConnectionBadge(doc, badge);
    observeConnectionStates(doc, badge);
    toolbar.appendChild(badge);

    if (typeof accounts.prepend === 'function') {
      accounts.prepend(toolbar);
    } else {
      accounts.appendChild(toolbar);
    }
    return toolbar;
  }

  function apply(doc) {
    const targetDoc = doc || (typeof document !== 'undefined' ? document : null);
    if (!targetDoc) {
      return;
    }
    mountAccountsToolbar(targetDoc);
  }

  const api = {
    STATUS_IDS,
    countConnected,
    updateConnectionBadge,
    observeConnectionStates,
    mountAccountsToolbar,
    apply,
  };

  if (typeof module !== 'undefined' && module.exports) {
    module.exports = api;
  }
  if (typeof document !== 'undefined') {
    if (document.readyState === 'loading') {
      document.addEventListener('DOMContentLoaded', () => apply(document));
    } else {
      apply(document);
    }
  }
})();
