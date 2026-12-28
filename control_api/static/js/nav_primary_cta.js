/* HT STUDIO Phase 1.4 — Five-destination nav labels and fixed "New Post" CTA. */
(function initPrimaryNavCta() {
  if (typeof document === 'undefined') {
    return;
  }

  const NAV_LABELS = Object.freeze({
    dashboard: 'الرئيسية',
    studio: 'المحتوى',
    analytics: 'التحليلات',
    calendar: 'التقويم',
    queue: 'الحسابات والإعدادات',
  });

  function updatePrimaryNavLabels(doc) {
    Object.keys(NAV_LABELS).forEach((workspace) => {
      const link = doc.querySelector('.primary-nav [data-workspace="' + workspace + '"]');
      if (!link) {
        return;
      }
      const icon = link.querySelector('span');
      const iconText = icon ? icon.textContent : '';
      link.textContent = '';
      if (icon) {
        const iconEl = doc.createElement('span');
        iconEl.setAttribute('aria-hidden', 'true');
        iconEl.textContent = iconText;
        link.appendChild(iconEl);
      }
      link.appendChild(doc.createTextNode(NAV_LABELS[workspace]));
    });
  }

  function mountNewPostFab(doc) {
    const shell = doc.querySelector('.app-shell');
    if (!shell || doc.getElementById('newPostFab')) {
      return null;
    }
    const fab = doc.createElement('a');
    fab.id = 'newPostFab';
    fab.className = 'ht-fab-new-post ht-button ht-button--primary';
    fab.href = '#studio';
    fab.setAttribute('aria-label', 'منشور جديد');
    fab.setAttribute('title', 'إنشاء منشور جديد');

    const plus = doc.createElement('span');
    plus.setAttribute('aria-hidden', 'true');
    plus.textContent = '+';

    const label = doc.createElement('span');
    label.textContent = 'منشور جديد';

    fab.appendChild(plus);
    fab.appendChild(label);
    shell.appendChild(fab);
    return fab;
  }

  function apply() {
    updatePrimaryNavLabels(document);
    mountNewPostFab(document);
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', apply);
  } else {
    apply();
  }
})();
