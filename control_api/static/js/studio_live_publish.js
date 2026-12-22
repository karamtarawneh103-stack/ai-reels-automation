(() => {
  'use strict';

  const SUPABASE_URL = 'https://tegpimletlqpubxkzqap.supabase.co';
  const SUPABASE_ANON_KEY = 'sb_publishable_APrHmvHOJBMnpX9ADpWSqw_mP8lYnda';

  function ensureToastStack() {
    let stack = document.getElementById('htToastStack');
    if (!stack) {
      stack = document.createElement('div');
      stack.id = 'htToastStack';
      stack.className = 'ht-toast-stack';
      stack.setAttribute('aria-live', 'polite');
      document.body.appendChild(stack);
    }
    return stack;
  }

  function showToast(message, kind = 'info', autoHideMs = 4500) {
    const stack = ensureToastStack();
    const el = document.createElement('div');
    el.className = 'ht-toast is-' + kind;
    if (kind === 'loading') {
      const sp = document.createElement('span');
      sp.className = 'ht-spinner';
      el.appendChild(sp);
    }
    const text = document.createElement('span');
    text.textContent = message;
    el.appendChild(text);
    stack.appendChild(el);
    if (autoHideMs > 0 && kind !== 'loading') {
      setTimeout(() => el.remove(), autoHideMs);
    }
    return {
      update(nextMsg, nextKind = 'success', hideAfterMs = 4500) {
        el.className = 'ht-toast is-' + nextKind;
        el.innerHTML = '';
        if (nextKind === 'loading') {
          const sp = document.createElement('span');
          sp.className = 'ht-spinner';
          el.appendChild(sp);
        }
        const t = document.createElement('span');
        t.textContent = nextMsg;
        el.appendChild(t);
        if (hideAfterMs > 0 && nextKind !== 'loading') {
          setTimeout(() => el.remove(), hideAfterMs);
        }
      },
      close() {
        el.remove();
      },
    };
  }

  window.htNotify = Object.assign(window.htNotify || function (message) { return showToast(message, 'info', 4500); }, {
    loading: (msg) => showToast(msg || 'جاري التنفيذ... يرجى الانتظار', 'loading', 0),
    success: (msg) => showToast(msg, 'success', 4500),
    error: (msg) => showToast(msg, 'error', 7000),
  });

  // Global feedback for Studio async actions (save/sync, upload, preflight)
  const originalFetch = window.fetch.bind(window);
  window.fetch = async (input, init) => {
    const url = typeof input === 'string' ? input : (input && input.url) || '';
    const method = String((init && init.method) || 'GET').toUpperCase();
    let toast = null;

    if (method !== 'GET' && url.includes('/api/v1/studio/drafts')) {
      toast = window.htNotify.loading('جاري حفظ ومزامنة المسودة على الخادم... يرجى الانتظار');
    } else if (method !== 'GET' && url.includes('/api/v1/studio/media')) {
      toast = window.htNotify.loading('جاري رفع وتجهيز ملف الوسائط... يرجى الانتظار');
    } else if (method !== 'GET' && url.includes('/api/v1/studio/preflight')) {
      toast = window.htNotify.loading('جاري فحص جاهزية المنشور...');
    }

    try {
      const resp = await originalFetch(input, init);
      if (toast) {
        if (resp.ok) {
          toast.update('تمت العملية بنجاح ✓', 'success', 3500);
        } else {
          toast.update('تعذّر إكمال العملية (HTTP ' + resp.status + ')', 'error', 6500);
        }
      }
      return resp;
    } catch (err) {
      if (toast) toast.update('تعذّر الاتصال بالخادم — تحقق من الإنترنت وحاول مجدداً.', 'error', 6500);
      throw err;
    }
  };

  async function getAccessToken() {
    if (!window.supabase) throw new Error('تعذّر الوصول إلى عميل المصادقة.');
    const sb = window.supabase.createClient(SUPABASE_URL, SUPABASE_ANON_KEY, {
      auth: { persistSession: true, autoRefreshToken: true },
    });
    const { data, error } = await sb.auth.getSession();
    if (error || !data || !data.session) throw new Error('سجّل الدخول أولاً.');
    return data.session.access_token;
  }

  function escapeHtml(value) {
    return String(value || '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  function mountLivePublishCard() {
    if (document.getElementById('htLivePublishCard')) return;
    const anchor =
      document.getElementById('studio') ||
      document.querySelector('[data-section="studio"]') ||
      document.querySelector('#studioComposer') ||
      document.querySelector('main.wrap');
    if (!anchor) return;

    const card = document.createElement('section');
    card.id = 'htLivePublishCard';
    card.className = 'ht-live-card';
    card.innerHTML = `
      <div class="ht-live-head">
        <h3>النشر الحي المباشر</h3>
        <span class="ht-live-badge">نشر يدوي محمي</span>
      </div>

      <div class="ht-timing-toggle">
        <button type="button" class="ht-timing-btn active" data-timing="now">نشر الآن فوراً</button>
        <button type="button" class="ht-timing-btn" data-timing="schedule">جدولة لوقت لاحق</button>
      </div>

      <div id="htScheduleHint" style="display:none;font-size:12px;color:#cbd5e1;margin-bottom:10px;">
        للجدولة، استخدم قسم الجداول الزمنية في تبويب «العمليات» مع بقاء الموافقة اليدوية مفعّلة.
      </div>

      <div id="htPublishNowFields">
        <div class="ht-live-grid">
          <label class="ht-platform-check"><input type="checkbox" id="htPubYT" checked> YouTube</label>
          <label class="ht-platform-check"><input type="checkbox" id="htPubFB" checked> Facebook</label>
          <label class="ht-platform-check"><input type="checkbox" id="htPubIG" checked> Instagram</label>
        </div>

        <div class="ht-live-field">
          <label for="htLiveTitle">العنوان (YouTube)</label>
          <input id="htLiveTitle" type="text" maxlength="100" placeholder="منصة HT Studio — إطلاق تجريبي">
        </div>

        <div class="ht-live-field">
          <label for="htLiveCaption">النص / الوصف</label>
          <textarea id="htLiveCaption" rows="4" placeholder="اكتب نص المنشور هنا..."></textarea>
        </div>

        <div class="ht-live-grid">
          <div class="ht-live-field">
            <label for="htYtPrivacy">خصوصية YouTube</label>
            <select id="htYtPrivacy">
              <option value="private" selected>خاص (Private — موصى به)</option>
              <option value="unlisted">غير مدرج (Unlisted)</option>
              <option value="public">عام (Public)</option>
            </select>
          </div>
          <div class="ht-live-field">
            <label for="htFbType">نوع منشور Facebook</label>
            <select id="htFbType">
              <option value="video" selected>فيديو (Video)</option>
              <option value="photo">صورة (Photo)</option>
              <option value="text">نص فقط (Text)</option>
            </select>
          </div>
          <div class="ht-live-field">
            <label for="htIgType">نوع منشور Instagram</label>
            <select id="htIgType">
              <option value="reel" selected>ريلز (Reel)</option>
              <option value="image">صورة (Image)</option>
            </select>
          </div>
        </div>

        <div class="ht-live-field">
          <label for="htLiveMediaId">ملف الوسائط المرفوع</label>
          <select id="htLiveMediaId">
            <option value="">جاري تحميل أحدث الملفات...</option>
          </select>
        </div>

        <label class="ht-live-confirm">
          <input type="checkbox" id="htLiveConfirm">
          أؤكد رغبتي في النشر الحي الفوري على المنصات المحددة أعلاه.
        </label>

        <button type="button" class="ht-live-submit" id="htLivePublishBtn">نشر الآن مباشرةً</button>
      </div>

      <div class="ht-live-results" id="htLiveResults"></div>
    `;

    anchor.appendChild(card);

    card.querySelectorAll('.ht-timing-btn').forEach((btn) => {
      btn.addEventListener('click', () => {
        card.querySelectorAll('.ht-timing-btn').forEach((b) => b.classList.remove('active'));
        btn.classList.add('active');
        const isNow = btn.dataset.timing === 'now';
        document.getElementById('htPublishNowFields').style.display = isNow ? '' : 'none';
        document.getElementById('htScheduleHint').style.display = isNow ? 'none' : '';
      });
    });

    async function refreshMediaOptions() {
      const sel = document.getElementById('htLiveMediaId');
      if (!sel) return;
      try {
        const token = await getAccessToken();
        const r = await originalFetch('/api/v1/studio/media-assets/recent', {
          headers: { Authorization: 'Bearer ' + token },
        });
        if (!r.ok) {
          sel.innerHTML = '<option value="">بدون وسائط (لنص Facebook فقط)</option>';
          return;
        }
        const data = await r.json();
        const items = Array.isArray(data.items) ? data.items : [];
        if (!items.length) {
          sel.innerHTML = '<option value="">لا توجد وسائط مرفوعة بعد</option>';
          return;
        }
        sel.innerHTML =
          '<option value="">بدون وسائط (لنص Facebook فقط)</option>' +
          items
            .map(
              (m) =>
                `<option value="${escapeHtml(m.id)}">${escapeHtml(m.original_filename || m.id)} (${escapeHtml(m.media_type || '')})</option>`
            )
            .join('');
      } catch (_err) {
        sel.innerHTML = '<option value="">بدون وسائط (لنص Facebook فقط)</option>';
      }
    }

    refreshMediaOptions();

    const btn = document.getElementById('htLivePublishBtn');
    btn.addEventListener('click', async () => {
      const platforms = [];
      if (document.getElementById('htPubYT').checked) platforms.push('youtube');
      if (document.getElementById('htPubFB').checked) platforms.push('facebook');
      if (document.getElementById('htPubIG').checked) platforms.push('instagram');

      const confirmLive = document.getElementById('htLiveConfirm').checked;
      if (!platforms.length) {
        window.htNotify.error('اختر منصة واحدة على الأقل.');
        return;
      }
      if (!confirmLive) {
        window.htNotify.error('فعّل مربع التأكيد قبل النشر الحي.');
        return;
      }

      btn.disabled = true;
      const toast = window.htNotify.loading('جاري النشر الحي على المنصات المحددة... يرجى الانتظار (قد يستغرق الفيديو دقيقة)');
      const resultsBox = document.getElementById('htLiveResults');
      resultsBox.innerHTML = '';

      try {
        const token = await getAccessToken();
        const resp = await originalFetch('/api/v1/studio/publish-now', {
          method: 'POST',
          headers: {
            Authorization: 'Bearer ' + token,
            'Content-Type': 'application/json',
          },
          body: JSON.stringify({
            platforms,
            title: document.getElementById('htLiveTitle').value.trim(),
            caption: document.getElementById('htLiveCaption').value.trim(),
            media_asset_id: document.getElementById('htLiveMediaId').value || null,
            youtube_privacy_status: document.getElementById('htYtPrivacy').value,
            facebook_post_type: document.getElementById('htFbType').value,
            instagram_post_type: document.getElementById('htIgType').value,
            confirm_live: true,
          }),
        });
        const data = await resp.json().catch(() => ({}));
        if (!resp.ok) {
          toast.update(data.detail || 'تعذّر تنفيذ النشر الحي.', 'error', 7000);
          return;
        }
        const rows = Array.isArray(data.results) ? data.results : [];
        resultsBox.innerHTML = rows
          .map((row) => {
            const cls = row.status === 'published' ? 'published' : 'failed';
            const link =
              row.url && String(row.url).startsWith('https://')
                ? ` · <a href="${escapeHtml(row.url)}" target="_blank" rel="noopener noreferrer">فتح المنشور</a>`
                : '';
            return `<div class="ht-live-result-item ${cls}"><strong>${escapeHtml(row.platform)}</strong>: ${escapeHtml(row.detail || row.status)}${link}</div>`;
          })
          .join('');
        if (data.status === 'published') {
          toast.update('تم النشر بنجاح على جميع المنصات المحددة ✓', 'success', 6000);
        } else if (data.status === 'partial') {
          toast.update('تم النشر جزئياً — راجع تفاصيل كل منصة بالأسفل.', 'error', 7000);
        } else {
          toast.update('لم يكتمل النشر — راجع رسالة الخطأ لكل منصة.', 'error', 7000);
        }
      } catch (err) {
        toast.update('خطأ أثناء الاتصال بالخادم: ' + (err.message || ''), 'error', 7000);
      } finally {
        btn.disabled = false;
      }
    });
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', () => setTimeout(mountLivePublishCard, 600));
  } else {
    setTimeout(mountLivePublishCard, 600);
  }
})();
