/* global module */
/* HT STUDIO Phase 1.5 — Accounts & Settings screen (#accounts) tabs and connection summary. */
(function initAccountsScreenV2() {
  const TABS = Object.freeze([
    { id: 'connections', label: 'الحسابات المتصلة' },
    { id: 'preferences', label: 'الإعدادات' },
    { id: 'queue', label: 'قائمة الانتظار' },
  ]);

  const STATUS_IDS = Object.freeze(['homeYoutubeStatus', 'homeFacebookStatus', 'homeInstagramStatus']);

  function setActiveTab(group, tabId) {
    if (!group || typeof group.querySelectorAll !== 'function') {
      return;
    }
    group.querySelectorAll('[data-accounts-tab-btn]').forEach((btn) => {
      const active = btn.getAttribute('data-accounts-tab-btn') === tabId;
      btn.classList.toggle('is-active', active);
      btn.setAttribute('aria-selected', active ? 'true' : 'false');
    });
  }

  function readElementState(el) {
    if (!el) {
      return '';
    }
    if (typeof el.getAttribute === 'function') {
      return String(el.getAttribute('data-state') || '').trim().toLowerCase();
    }
    if (el.dataset && typeof el.dataset.state === 'string') {
      return el.dataset.state.trim().toLowerCase();
    }
    return '';
  }

  function countConnected(doc) {
    let connected = 0;
    STATUS_IDS.forEach((id) => {
      const el = doc.getElementById(id);
      if (readElementState(el) === 'verified') {
        connected += 1;
      }
    });
    return connected;
  }

  function updateConnectionBadge(doc, badge) {
    if (!badge) {
      return;
    }
    const connected = countConnected(doc);
    const total = STATUS_IDS.length;
    badge.textContent = 'الحسابات المتصلة: ' + connected + ' من ' + total;
    badge.classList.toggle('is-ok', connected === total);
    badge.classList.toggle('is-warn', connected < total);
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
    toolbar.setAttribute('aria-label', 'أقسام الحسابات والإعدادات');

    const tabsGroup = doc.createElement('div');
    tabsGroup.className = 'ht-accounts-tabs';
    tabsGroup.setAttribute('role', 'tablist');

    const badge = doc.createElement('div');
    badge.id = 'accountsConnectionBadge';
    badge.className = 'ht-accounts-status-badge';
    badge.setAttribute('aria-live', 'polite');

    TABS.forEach((item) => {
      const btn = doc.createElement('button');
      btn.type = 'button';
      btn.setAttribute('role', 'tab');
      const isDefault = item.id === 'connections';
      btn.className = isDefault ? 'ht-accounts-tab-btn is-active' : 'ht-accounts-tab-btn';
      btn.setAttribute('data-accounts-tab-btn', item.id);
      btn.setAttribute('aria-selected', isDefault ? 'true' : 'false');
      btn.textContent = item.label;
      btn.addEventListener('click', () => {
        accounts.setAttribute('data-accounts-tab', item.id);
        setActiveTab(tabsGroup, item.id);
      });
      tabsGroup.appendChild(btn);
    });

    accounts.setAttribute('data-accounts-tab', 'connections');
    updateConnectionBadge(doc, badge);
    observeConnectionStates(doc, badge);
    toolbar.appendChild(tabsGroup);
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
    TABS,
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
