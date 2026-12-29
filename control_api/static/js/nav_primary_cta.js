/* global module */
/* HT STUDIO Phase 1.4 — Five-destination nav labels, accurate routing, and fixed "New Post" CTA. */
(function initPrimaryNavCta() {
  const NAV_ITEMS = Object.freeze([
    { source: 'dashboard', target: 'dashboard', label: 'الرئيسية' },
    { source: 'studio', target: 'studio', label: 'المحتوى' },
    { source: 'analytics', target: 'analytics', label: 'التحليلات' },
    { source: 'calendar', target: 'calendar', label: 'التقويم' },
    { source: 'queue', target: 'accounts', label: 'الحسابات والإعدادات' },
  ]);

  const ACCOUNTS_GROUP = new Set(['accounts', 'settings']);
  const CALENDAR_GROUP = new Set(['calendar', 'queue']);

  function resolveTarget(hashValue) {
    const raw = String(hashValue || '');
    const cleaned = raw.replace(/^#/, '').trim();
    const match = cleaned.match(/(?:^|&)section=([a-zA-Z0-9_-]+)/);
    return match ? match[1] : cleaned;
  }

  function updatePrimaryNavLabels(doc) {
    NAV_ITEMS.forEach((item) => {
      const link =
        doc.querySelector('.primary-nav [data-workspace="' + item.source + '"]') ||
        doc.querySelector('.primary-nav [data-workspace="' + item.target + '"]');
      if (!link) {
        return;
      }
      const icon = link.querySelector('span');
      const iconText = icon ? icon.textContent : '';
      link.setAttribute('data-workspace', item.target);
      link.setAttribute('href', '#' + item.target);
      link.textContent = '';
      if (icon) {
        const iconEl = doc.createElement('span');
        iconEl.setAttribute('aria-hidden', 'true');
        iconEl.textContent = iconText;
        link.appendChild(iconEl);
      }
      link.appendChild(doc.createTextNode(item.label));
    });
  }

  function syncActiveNavGroup(doc, loc) {
    const current = resolveTarget(loc ? loc.hash : '');
    const accountsLink = doc.querySelector('.primary-nav [data-workspace="accounts"]');
    if (accountsLink) {
      accountsLink.classList.toggle('is-current-group', ACCOUNTS_GROUP.has(current));
    }
    const calendarLink = doc.querySelector('.primary-nav [data-workspace="calendar"]');
    if (calendarLink) {
      calendarLink.classList.toggle('is-current-group', CALENDAR_GROUP.has(current));
    }
  }

  function focusComposer(doc) {
    const target =
      doc.getElementById('studioMasterText') || doc.getElementById('studioTitle') || doc.getElementById('studio');
    if (target && typeof target.focus === 'function') {
      target.focus();
      return true;
    }
    return false;
  }

  function mountNewPostFab(doc, loc) {
    const shell = doc.querySelector('.app-shell');
    if (!shell) {
      return null;
    }
    const existing = doc.getElementById('newPostFab');
    if (existing) {
      return existing;
    }
    const fab = doc.createElement('a');
    fab.id = 'newPostFab';
    fab.className = 'ht-fab-new-post ht-button ht-button--primary';
    fab.href = '#studio';
    fab.setAttribute('data-workspace', 'studio');
    fab.setAttribute('aria-label', 'منشور جديد');
    fab.setAttribute('title', 'إنشاء منشور جديد');

    const plus = doc.createElement('span');
    plus.setAttribute('aria-hidden', 'true');
    plus.textContent = '+';

    const label = doc.createElement('span');
    label.textContent = 'منشور جديد';

    fab.appendChild(plus);
    fab.appendChild(label);
    fab.addEventListener('click', () => {
      if (loc && loc.hash !== '#studio') {
        loc.hash = '#studio';
      }
      focusComposer(doc);
    });
    shell.appendChild(fab);
    return fab;
  }

  function apply(doc, win) {
    const targetDoc = doc || (typeof document !== 'undefined' ? document : null);
    const targetWin = win || (typeof window !== 'undefined' ? window : null);
    if (!targetDoc) {
      return;
    }
    const loc = targetWin && targetWin.location ? targetWin.location : null;
    updatePrimaryNavLabels(targetDoc);
    mountNewPostFab(targetDoc, loc);
    syncActiveNavGroup(targetDoc, loc);
    if (targetWin && typeof targetWin.addEventListener === 'function') {
      targetWin.addEventListener('hashchange', () => syncActiveNavGroup(targetDoc, loc));
    }
  }

  const api = {
    NAV_ITEMS,
    ACCOUNTS_GROUP,
    CALENDAR_GROUP,
    updatePrimaryNavLabels,
    syncActiveNavGroup,
    focusComposer,
    mountNewPostFab,
    apply,
  };

  if (typeof module !== 'undefined' && module.exports) {
    module.exports = api;
  }
  if (typeof document !== 'undefined') {
    if (document.readyState === 'loading') {
      document.addEventListener('DOMContentLoaded', () => apply(document, window));
    } else {
      apply(document, window);
    }
  }
})();
