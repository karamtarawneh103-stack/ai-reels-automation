/* global module */
/* HT STUDIO — Schedule & Approvals screen (#calendar / #queue) sub-navigation tabs. */
(function initScheduleTabsV2() {
  const TABS = Object.freeze([
    { id: 'calendar', href: '#calendar', label: 'التقويم' },
    { id: 'queue', href: '#queue', label: 'الموافقات والطابور' },
  ]);

  function resolveActiveSection(hashValue, fallbackId) {
    const raw = String(hashValue || '');
    const cleaned = raw.replace(/^#/, '').trim();
    const match = cleaned.match(/(?:^|&)section=([a-zA-Z0-9_-]+)/);
    const target = match ? match[1] : cleaned;
    if (target === 'calendar' || target === 'queue') {
      return target;
    }
    return fallbackId || '';
  }

  function syncActiveTabs(doc, activeId) {
    if (!doc) {
      return;
    }
    TABS.forEach((sectionTab) => {
      const nav = doc.getElementById('scheduleTabs_' + sectionTab.id);
      if (!nav || typeof nav.querySelectorAll !== 'function') {
        return;
      }
      const currentId = activeId || sectionTab.id;
      nav.querySelectorAll('a[data-schedule-tab]').forEach((link) => {
        const isCurrent = link.getAttribute('data-schedule-tab') === currentId;
        link.classList.toggle('is-active', isCurrent);
        if (isCurrent) {
          link.setAttribute('aria-current', 'page');
        } else if (typeof link.removeAttribute === 'function') {
          link.removeAttribute('aria-current');
        }
      });
    });
  }

  function mountScheduleTabs(doc, sectionId, loc) {
    const section = doc.getElementById(sectionId);
    if (!section) {
      return null;
    }
    const existingId = 'scheduleTabs_' + sectionId;
    const existing = doc.getElementById(existingId);
    if (existing) {
      return existing;
    }
    const nav = doc.createElement('nav');
    nav.id = existingId;
    nav.className = 'ht-schedule-tabs';
    nav.setAttribute('aria-label', 'أقسام الجدولة والموافقات');

    TABS.forEach((tab) => {
      const link = doc.createElement('a');
      const isCurrent = tab.id === sectionId;
      link.className = isCurrent ? 'ht-schedule-tab is-active' : 'ht-schedule-tab';
      link.href = tab.href;
      link.setAttribute('data-schedule-tab', tab.id);
      if (isCurrent) {
        link.setAttribute('aria-current', 'page');
      }
      link.textContent = tab.label;
      if (typeof link.addEventListener === 'function') {
        link.addEventListener('click', () => {
          if (loc && loc.hash !== tab.href) {
            loc.hash = tab.href;
          }
          syncActiveTabs(doc, tab.id);
        });
      }
      nav.appendChild(link);
    });

    let sectionHead = null;
    if (typeof section.querySelector === 'function') {
      sectionHead = section.querySelector('div.section-head');
    }
    if (sectionHead && typeof section.insertBefore === 'function') {
      section.insertBefore(nav, sectionHead);
    } else if (typeof section.prepend === 'function') {
      section.prepend(nav);
    } else {
      section.appendChild(nav);
    }
    return nav;
  }

  function apply(doc, win) {
    const targetDoc = doc || (typeof document !== 'undefined' ? document : null);
    const targetWin = win || (typeof window !== 'undefined' ? window : null);
    if (!targetDoc) {
      return;
    }
    const loc = targetWin && targetWin.location ? targetWin.location : null;
    mountScheduleTabs(targetDoc, 'calendar', loc);
    mountScheduleTabs(targetDoc, 'queue', loc);
    if (loc) {
      const active = resolveActiveSection(loc.hash, '');
      if (active === 'calendar' || active === 'queue') {
        syncActiveTabs(targetDoc, active);
      }
    }
    if (targetWin && typeof targetWin.addEventListener === 'function') {
      targetWin.addEventListener('hashchange', () => {
        const active = resolveActiveSection(loc ? loc.hash : '', '');
        if (active === 'calendar' || active === 'queue') {
          syncActiveTabs(targetDoc, active);
        }
      });
    }
  }

  const api = {
    TABS,
    resolveActiveSection,
    syncActiveTabs,
    mountScheduleTabs,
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
