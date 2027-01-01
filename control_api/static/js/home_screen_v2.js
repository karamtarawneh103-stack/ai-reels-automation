/* global module, MutationObserver */
/* HT STUDIO Phase 1.5 — Home screen (#dashboard) quick actions and reactive connection summary. */
(function initHomeScreenV2() {
  const PLATFORM_IDS = Object.freeze(['homeYoutubeStatus', 'homeFacebookStatus', 'homeInstagramStatus']);
  const QUICK_ACTIONS = Object.freeze([
    { href: '#studio', title: 'منشور جديد', subtitle: 'إعداد المحتوى والمعاينة قبل النشر' },
    { href: '#calendar', title: 'عرض التقويم', subtitle: 'متابعة المواعيد المجدولة والقادمة' },
    { href: '#analytics', title: 'مراجعة التحليلات', subtitle: 'قياس الأداء والمتابعين الجدد' },
  ]);

  const LINKED_STATES = Object.freeze(['verified', 'connected', 'ready', 'stale']);
  const ATTENTION_STATES = Object.freeze([
    'needs_reconnect',
    'permission_missing',
    'asset_unavailable',
    'temp_error',
    'disconnected',
    'error',
  ]);

  function summarizePlatformStates(states) {
    const list = Array.isArray(states) ? states : [];
    const total = list.length || PLATFORM_IDS.length;
    let connected = 0;
    let attention = 0;
    let loading = 0;
    list.forEach((state) => {
      const raw = String(state || '');
      const normalized = raw.trim().toLowerCase();
      if (LINKED_STATES.includes(normalized)) {
        connected += 1;
      } else if (ATTENTION_STATES.includes(normalized)) {
        attention += 1;
      } else if (normalized === 'loading' || normalized === '') {
        loading += 1;
      }
    });

    if (loading === total) {
      return { text: 'جارٍ فحص الحسابات…', tone: 'info', connected, total };
    }
    if (attention > 0) {
      if (connected === 0) {
        return { text: 'لا توجد منصات مرتبطة', tone: 'error', connected, total };
      }
      return { text: connected + ' من ' + total + ' منصات مرتبطة', tone: 'warning', connected, total };
    }
    if (connected === total) {
      return { text: connected + ' من ' + total + ' منصات مرتبطة', tone: 'success', connected, total };
    }
    return { text: connected + ' من ' + total + ' منصات مرتبطة', tone: 'info', connected, total };
  }

  function updateConnectionSummary(doc, badge) {
    if (!doc || !badge) {
      return null;
    }
    const states = PLATFORM_IDS.map((id) => {
      const el = doc.getElementById(id);
      return el ? el.getAttribute('data-state') : '';
    });
    const summary = summarizePlatformStates(states);
    badge.setAttribute('data-tone', summary.tone);
    badge.textContent = summary.text;
    return summary;
  }

  function observeConnectionStates(doc, badge, ObserverCtor) {
    const Observer = ObserverCtor || (typeof MutationObserver === 'function' ? MutationObserver : null);
    if (!Observer || !doc || !badge) {
      return null;
    }
    const observer = new Observer(() => {
      updateConnectionSummary(doc, badge);
    });
    PLATFORM_IDS.forEach((id) => {
      const el = doc.getElementById(id);
      if (el) {
        observer.observe(el, { attributes: true, attributeFilter: ['data-state'] });
      }
    });
    return observer;
  }

  function mountConnectionSummary(doc) {
    const heading = doc.querySelector('#dashboard .home-accounts-heading');
    if (!heading) {
      return null;
    }
    let badge = doc.getElementById('homeConnectionSummaryBadge');
    const isNew = !badge;
    if (!badge) {
      badge = doc.createElement('span');
      badge.id = 'homeConnectionSummaryBadge';
      badge.className = 'ht-home-summary-badge';
      badge.setAttribute('role', 'status');
      badge.setAttribute('aria-live', 'polite');
      heading.appendChild(badge);
    }
    updateConnectionSummary(doc, badge);
    if (isNew) {
      observeConnectionStates(doc, badge);
    }
    return badge;
  }

  function mountQuickActions(doc) {
    const dashboard = doc.getElementById('dashboard');
    if (!dashboard) {
      return null;
    }
    const existing = doc.getElementById('homeQuickActions');
    if (existing) {
      return existing;
    }
    const bar = doc.createElement('nav');
    bar.id = 'homeQuickActions';
    bar.className = 'ht-home-quick-actions';
    bar.setAttribute('aria-label', 'إجراءات سريعة');

    QUICK_ACTIONS.forEach((item) => {
      const card = doc.createElement('a');
      card.className = 'ht-home-action-card';
      card.href = item.href;

      const title = doc.createElement('strong');
      title.textContent = item.title;

      const subtitle = doc.createElement('span');
      subtitle.textContent = item.subtitle;

      card.appendChild(title);
      card.appendChild(subtitle);
      bar.appendChild(card);
    });

    const focusCard = doc.querySelector('#dashboard .home-focus-card');
    if (focusCard && typeof focusCard.insertAdjacentElement === 'function') {
      focusCard.insertAdjacentElement('afterend', bar);
    } else {
      dashboard.appendChild(bar);
    }
    return bar;
  }

  function apply(doc) {
    const targetDoc = doc || (typeof document !== 'undefined' ? document : null);
    if (!targetDoc) {
      return;
    }
    mountQuickActions(targetDoc);
    mountConnectionSummary(targetDoc);
  }

  const api = {
    PLATFORM_IDS,
    QUICK_ACTIONS,
    summarizePlatformStates,
    updateConnectionSummary,
    observeConnectionStates,
    mountConnectionSummary,
    mountQuickActions,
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
