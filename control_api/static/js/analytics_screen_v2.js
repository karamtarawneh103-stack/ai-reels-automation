/* global module */
/* HT STUDIO Phase 1.5 — Analytics screen (#analytics) range selector and status summary. */
(function initAnalyticsScreenV2() {
  const RANGES = Object.freeze([
    { id: '7d', label: 'آخر 7 أيام' },
    { id: '30d', label: 'آخر 30 يوماً' },
    { id: '90d', label: 'آخر 90 يوماً' },
  ]);

  function setActiveRange(group, rangeId) {
    if (!group || typeof group.querySelectorAll !== 'function') {
      return;
    }
    group.querySelectorAll('[data-analytics-range-btn]').forEach((btn) => {
      const active = btn.getAttribute('data-analytics-range-btn') === rangeId;
      btn.classList.toggle('is-active', active);
      btn.setAttribute('aria-pressed', active ? 'true' : 'false');
    });
  }

  function findRangeLabel(rangeId) {
    const match = RANGES.find((item) => item.id === rangeId);
    return match ? match.label : RANGES[0].label;
  }

  function mountAnalyticsToolbar(doc) {
    const analytics = doc.getElementById('analytics');
    if (!analytics) {
      return null;
    }
    const existing = doc.getElementById('analyticsScreenToolbar');
    if (existing) {
      return existing;
    }

    const toolbar = doc.createElement('div');
    toolbar.id = 'analyticsScreenToolbar';
    toolbar.className = 'ht-analytics-toolbar';
    toolbar.setAttribute('role', 'region');
    toolbar.setAttribute('aria-label', 'خيارات نطاق التحليلات');

    const rangesGroup = doc.createElement('div');
    rangesGroup.className = 'ht-analytics-ranges';

    const summary = doc.createElement('div');
    summary.id = 'analyticsRangeSummary';
    summary.className = 'ht-analytics-summary';
    summary.setAttribute('aria-live', 'polite');

    function updateSummary(rangeId) {
      summary.textContent = 'النطاق المعروض: ' + findRangeLabel(rangeId);
    }

    RANGES.forEach((item) => {
      const btn = doc.createElement('button');
      btn.type = 'button';
      const isDefault = item.id === '30d';
      btn.className = isDefault ? 'ht-analytics-range-btn is-active' : 'ht-analytics-range-btn';
      btn.setAttribute('data-analytics-range-btn', item.id);
      btn.setAttribute('aria-pressed', isDefault ? 'true' : 'false');
      btn.textContent = item.label;
      btn.addEventListener('click', () => {
        analytics.setAttribute('data-analytics-range', item.id);
        setActiveRange(rangesGroup, item.id);
        updateSummary(item.id);
      });
      rangesGroup.appendChild(btn);
    });

    analytics.setAttribute('data-analytics-range', '30d');
    updateSummary('30d');
    toolbar.appendChild(rangesGroup);
    toolbar.appendChild(summary);

    if (typeof analytics.prepend === 'function') {
      analytics.prepend(toolbar);
    } else {
      analytics.appendChild(toolbar);
    }
    return toolbar;
  }

  function apply(doc) {
    const targetDoc = doc || (typeof document !== 'undefined' ? document : null);
    if (!targetDoc) {
      return;
    }
    mountAnalyticsToolbar(targetDoc);
  }

  const api = {
    RANGES,
    mountAnalyticsToolbar,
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
