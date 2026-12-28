/* global module */
/* HT STUDIO Phase 1.5 — Calendar screen (#calendar) filter and view-mode toolbar. */
(function initCalendarScreenV2() {
  const FILTERS = Object.freeze([
    { id: 'all', label: 'الكل' },
    { id: 'scheduled', label: 'مجدول' },
    { id: 'pending', label: 'قيد المراجعة' },
    { id: 'published', label: 'منشور' },
  ]);

  const VIEWS = Object.freeze([
    { id: 'list', label: 'قائمة' },
    { id: 'grid', label: 'شبكة' },
  ]);

  function setGroupState(container, attrName, value) {
    if (!container || typeof container.querySelectorAll !== 'function') {
      return;
    }
    container.querySelectorAll('[' + attrName + ']').forEach((btn) => {
      const active = btn.getAttribute(attrName) === value;
      btn.classList.toggle('is-active', active);
      btn.setAttribute('aria-pressed', active ? 'true' : 'false');
    });
  }

  function mountCalendarToolbar(doc) {
    const calendar = doc.getElementById('calendar');
    if (!calendar) {
      return null;
    }
    const existing = doc.getElementById('calendarScreenToolbar');
    if (existing) {
      return existing;
    }
    const toolbar = doc.createElement('div');
    toolbar.id = 'calendarScreenToolbar';
    toolbar.className = 'ht-calendar-toolbar';
    toolbar.setAttribute('role', 'region');
    toolbar.setAttribute('aria-label', 'خيارات عرض التقويم');

    const filtersGroup = doc.createElement('div');
    filtersGroup.className = 'ht-calendar-filters';
    FILTERS.forEach((item) => {
      const btn = doc.createElement('button');
      btn.type = 'button';
      btn.className = item.id === 'all' ? 'ht-calendar-btn is-active' : 'ht-calendar-btn';
      btn.setAttribute('data-calendar-filter-btn', item.id);
      btn.setAttribute('aria-pressed', item.id === 'all' ? 'true' : 'false');
      btn.textContent = item.label;
      btn.addEventListener('click', () => {
        calendar.setAttribute('data-calendar-filter', item.id);
        setGroupState(filtersGroup, 'data-calendar-filter-btn', item.id);
      });
      filtersGroup.appendChild(btn);
    });

    const viewsGroup = doc.createElement('div');
    viewsGroup.className = 'ht-calendar-views';
    VIEWS.forEach((item) => {
      const btn = doc.createElement('button');
      btn.type = 'button';
      btn.className = item.id === 'list' ? 'ht-calendar-btn is-active' : 'ht-calendar-btn';
      btn.setAttribute('data-calendar-view-btn', item.id);
      btn.setAttribute('aria-pressed', item.id === 'list' ? 'true' : 'false');
      btn.textContent = item.label;
      btn.addEventListener('click', () => {
        calendar.setAttribute('data-calendar-view', item.id);
        setGroupState(viewsGroup, 'data-calendar-view-btn', item.id);
      });
      viewsGroup.appendChild(btn);
    });

    calendar.setAttribute('data-calendar-filter', 'all');
    calendar.setAttribute('data-calendar-view', 'list');
    toolbar.appendChild(filtersGroup);
    toolbar.appendChild(viewsGroup);
    if (typeof calendar.prepend === 'function') {
      calendar.prepend(toolbar);
    } else {
      calendar.appendChild(toolbar);
    }
    return toolbar;
  }

  function apply(doc) {
    const targetDoc = doc || (typeof document !== 'undefined' ? document : null);
    if (!targetDoc) {
      return;
    }
    mountCalendarToolbar(targetDoc);
  }

  const api = {
    FILTERS,
    VIEWS,
    mountCalendarToolbar,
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
