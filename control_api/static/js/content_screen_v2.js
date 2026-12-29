/* global module */
/* HT STUDIO Phase 1.5 — Content & Studio screen (#studio / #contentLibrary) sub-nav and char meters. */
(function initContentScreenV2() {
  const LIMITS = Object.freeze({
    studioInstagramCaption: { max: 2200, warnRatio: 0.9, label: 'Instagram' },
    studioYoutubeTitle: { max: 100, warnRatio: 0.85, label: 'YouTube' },
  });

  const TABS = Object.freeze([
    { id: 'studio', href: '#studio', label: 'المحرر' },
    { id: 'contentLibrary', href: '#contentLibrary', label: 'مكتبة المحتوى' },
  ]);

  function computeCharBudget(value, max, warnRatio) {
    const length = String(value || '').length;
    const limit = Number(max) || 0;
    const ratio = limit > 0 ? length / limit : 0;
    let tone = 'info';
    if (length > limit) {
      tone = 'error';
    } else if (ratio >= (warnRatio || 0.9)) {
      tone = 'warning';
    }
    return {
      length,
      max: limit,
      tone,
      text: length + ' / ' + limit + ' حرف',
    };
  }

  function mountContentTabs(doc, sectionId) {
    const section = doc.getElementById(sectionId);
    if (!section) {
      return null;
    }
    const existingId = 'contentTabs_' + sectionId;
    const existing = doc.getElementById(existingId);
    if (existing) {
      return existing;
    }
    const nav = doc.createElement('nav');
    nav.id = existingId;
    nav.className = 'ht-content-tabs';
    nav.setAttribute('aria-label', 'أقسام المحتوى');

    TABS.forEach((tab) => {
      const link = doc.createElement('a');
      link.className = tab.id === sectionId ? 'ht-content-tab is-active' : 'ht-content-tab';
      link.href = tab.href;
      if (tab.id === sectionId) {
        link.setAttribute('aria-current', 'page');
      }
      link.textContent = tab.label;
      nav.appendChild(link);
    });

    if (typeof section.prepend === 'function') {
      section.prepend(nav);
    } else {
      section.appendChild(nav);
    }
    return nav;
  }

  function updateCharMeter(doc, fieldId) {
    const spec = LIMITS[fieldId];
    const field = doc.getElementById(fieldId);
    if (!spec || !field || !field.parentNode) {
      return null;
    }
    const meterId = fieldId + '_meter';
    let meter = doc.getElementById(meterId);
    if (!meter) {
      meter = doc.createElement('span');
      meter.id = meterId;
      meter.className = 'ht-char-meter';
      meter.setAttribute('aria-live', 'polite');
      field.parentNode.appendChild(meter);
    }
    const status = computeCharBudget(field.value, spec.max, spec.warnRatio);
    meter.setAttribute('data-tone', status.tone);
    meter.textContent = status.text;
    return status;
  }

  function apply(doc) {
    const targetDoc = doc || (typeof document !== 'undefined' ? document : null);
    if (!targetDoc) {
      return;
    }
    mountContentTabs(targetDoc, 'studio');
    mountContentTabs(targetDoc, 'contentLibrary');
    Object.keys(LIMITS).forEach((fieldId) => {
      const field = targetDoc.getElementById(fieldId);
      updateCharMeter(targetDoc, fieldId);
      if (field && typeof field.addEventListener === 'function') {
        field.addEventListener('input', () => updateCharMeter(targetDoc, fieldId));
      }
    });
  }

  const api = {
    LIMITS,
    TABS,
    computeCharBudget,
    mountContentTabs,
    updateCharMeter,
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
