(() => {
  'use strict';

  const $ = (id) => document.getElementById(id);
  let getSession = async () => null;
  let isAuthenticated = () => false;
  let refreshTimer = null;
  let isRefreshing = false;
  let refreshSequence = 0;

  function formatTimestamp(value, emptyLabel = 'لم تُسجّل بعد') {
    if (!value) return emptyLabel;
    if (window.HTStudioDate && typeof window.HTStudioDate.format === 'function') {
      const formatted = window.HTStudioDate.format(value);
      return formatted === '—' ? 'غير متاح' : formatted;
    }
    const date = new Date(value);
    if (Number.isNaN(date.getTime())) return 'غير متاح';
    return date.toLocaleString('ar-JO', {
      dateStyle: 'medium',
      timeStyle: 'short',
      hour12: true,
    });
  }

  function renderHealth(payload) {
    const scheduler = payload.scheduler || {};
    const status = $('homeSchedulerStatus');
    const lastTick = $('homeSchedulerLastTick');
    const lastOutcome = $('homeSchedulerLastOutcome');
    const checked = $('homeRuntimeChecked');
    const notice = $('homeRuntimeNotice');

    if (status) {
      status.textContent = scheduler.message || 'حالة المجدول غير متاحة.';
      status.dataset.state = scheduler.status || 'unknown';
    }
    if (lastTick) lastTick.textContent = formatTimestamp(scheduler.last_tick_at);
    if (lastOutcome) lastOutcome.textContent = scheduler.last_outcome_label || 'لا توجد نتيجة مسجلة';
    if (checked) checked.textContent = 'آخر فحص للوحة: ' + formatTimestamp(payload.checked_at, 'الآن');

    if (!notice) return;
    const accountIssues = (Array.isArray(payload.accounts) ? payload.accounts : [])
      .filter((item) => item.status !== 'connected')
      .map((item) => {
        const accountName = item.account_name ? ' — ' + item.account_name : '';
        const reason = item.attention_reason ? ' (' + item.attention_reason + ')' : '';
        return item.label + ': ' + item.status_label + accountName + reason;
      });
    const notices = [];
    if (scheduler.warning) notices.push('تنبيه المجدول: ' + (scheduler.message || 'تحتاج حالة التشغيل إلى مراجعة.'));
    if (accountIssues.length) notices.push('حسابات تحتاج متابعة: ' + accountIssues.join(' · '));
    if (!notices.length) notices.push('لا توجد تنبيهات حالية؛ حالات الاتصال المسجلة سليمة.');
    notice.textContent = notices.join('\n');
    notice.dataset.state = scheduler.warning || accountIssues.length ? 'warning' : 'ok';
    notice.hidden = false;
  }

  function renderError(error) {
    const status = $('homeSchedulerStatus');
    const checked = $('homeRuntimeChecked');
    const notice = $('homeRuntimeNotice');
    const message = error && typeof error.message === 'string' ? error.message : 'تعذر تحديث مؤشر صحة التشغيل.';
    if (status) {
      status.textContent = 'تعذر تحميل حالة المجدول.';
      status.dataset.state = 'warning';
    }
    if (checked) checked.textContent = 'آخر محاولة فحص: ' + formatTimestamp(new Date().toISOString());
    if (notice) {
      notice.textContent = message;
      notice.dataset.state = 'warning';
      notice.hidden = false;
    }
  }

  async function refresh(token) {
    if (isRefreshing || !isAuthenticated()) return;
    isRefreshing = true;
    const sequence = ++refreshSequence;
    const button = $('homeRuntimeRefresh');
    if (button) button.disabled = true;
    try {
      const session = await getSession();
      const accessToken = session && session.access_token ? session.access_token : token;
      const ownerId = session && session.user ? session.user.id : null;
      if (!accessToken || !isAuthenticated()) return;
      const response = await fetch('/api/v1/studio/runtime-health', {
        headers: { Authorization: 'Bearer ' + accessToken },
        cache: 'no-store',
      });
      const payload = await response.json();
      if (!response.ok) {
        throw new Error(payload.detail || 'تعذر تحميل مؤشر صحة التشغيل.');
      }
      const currentSession = await getSession();
      if (sequence === refreshSequence && isAuthenticated() && (!ownerId || currentSession?.user?.id === ownerId)) {
        renderHealth(payload);
      }
    } catch (error) {
      if (sequence === refreshSequence && isAuthenticated()) renderError(error);
    } finally {
      if (sequence === refreshSequence) {
        isRefreshing = false;
        if (button) button.disabled = false;
      }
    }
  }

  function start(token) {
    if (!isAuthenticated()) return;
    if (refreshTimer !== null) window.clearInterval(refreshTimer);
    void refresh(token);
    refreshTimer = window.setInterval(() => {
      if (!isAuthenticated()) {
        stop();
        return;
      }
      if (document.visibilityState === 'visible') void refresh();
    }, 60_000);
  }

  function stop() {
    refreshSequence += 1;
    if (refreshTimer !== null) {
      window.clearInterval(refreshTimer);
      refreshTimer = null;
    }
    isRefreshing = false;
    const button = $('homeRuntimeRefresh');
    if (button) button.disabled = false;
  }

  function configure(options = {}) {
    if (typeof options.getSession === 'function') getSession = options.getSession;
    if (typeof options.isAuthenticated === 'function') isAuthenticated = options.isAuthenticated;
  }

  const refreshButton = $('homeRuntimeRefresh');
  if (refreshButton) {
    refreshButton.addEventListener('click', () => void refresh());
  }

  window.HTStudioRuntimeHealth = { configure, refresh, start, stop };
})();
