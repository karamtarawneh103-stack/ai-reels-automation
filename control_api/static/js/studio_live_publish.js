/* HT STUDIO — owner-confirmed "Publish Now" card, bridged to the studio editor.
 *
 * - Authentication and requests go through HTStudioComposer.requestApi (one
 *   Supabase client for the whole dashboard).
 * - Fields follow the open draft until the owner edits the card by hand.
 * - Every publish intent carries its own idempotency key. A request whose
 *   outcome is unknown keeps its key, so pressing the button again asks the
 *   server for the recorded result instead of publishing twice.
 */
(() => {
  'use strict';

  const $ = (id) => document.getElementById(id);
  const PLATFORM_INPUTS = { youtube: 'htPubYT', facebook: 'htPubFB', instagram: 'htPubIG' };
  const PLATFORM_LABELS = { youtube: 'YouTube', facebook: 'Facebook', instagram: 'Instagram' };
  const FB_TYPE_LABELS = { text: 'نص', photo: 'صورة', video: 'فيديو', reel: 'Reel' };
  const IG_TYPE_LABELS = { reel: 'Reel', image: 'صورة' };
  const PRIVACY_LABELS = { private: 'خاص', unlisted: 'غير مدرج', public: 'عام' };

  // Server error codes (X-HT-Error-Code) raised before any platform request is made.
  const NOTHING_SENT_CODES = new Set([
    'idempotency_store_unavailable', 'meta_graph_version_missing', 'media_url_unavailable', 'media_download_failed',
  ]);
  // The request is on record but its result is not: publishing may have happened.
  const IN_FLIGHT_CODES = new Set(['duplicate_publish_in_flight', 'idempotency_persist_failed']);

  /* What a failed request means for the next press of the button:
   *   in_flight    — recorded without a trustworthy result; the owner must check the platforms.
   *   nothing_sent — rejected before any platform call; the next attempt is a new request.
   *   unknown      — network loss, proxy timeout or unnamed server error; keep the key and ask again. */
  function classifyPublishFailure(error) {
    const status = Number(error && error.status) || 0;
    const code = String((error && error.errorCode) || '');
    if (IN_FLIGHT_CODES.has(code)) return 'in_flight';
    if ((status >= 400 && status < 500) || NOTHING_SENT_CODES.has(code)) return 'nothing_sent';
    return 'unknown';
  }

  /* One key per publish intent: the same request keeps its key until its outcome is
   * known; any change to what would be published starts a new intent. */
  function reserveIdempotencyKey(pending, signature, createKey) {
    return pending && pending.signature === signature ? pending : { key: createKey(), signature };
  }
  // end of publish decision helpers

  let mediaItems = [];
  // { key, signature }: kept while the outcome of the last request is unknown.
  let pendingPublish = null;

  function notify(message, type) {
    return typeof window.htNotify === 'function' ? window.htNotify(message, { type }) : null;
  }

  function loadingNotice(message) {
    const api = window.htNotify;
    return api && typeof api.loading === 'function' ? api.loading(message) : { update() {}, close() {} };
  }

  function newIdempotencyKey() {
    if (window.crypto && typeof window.crypto.randomUUID === 'function') return window.crypto.randomUUID();
    const bytes = new Uint8Array(16);
    window.crypto.getRandomValues(bytes);
    bytes[6] = (bytes[6] & 0x0f) | 0x40;
    bytes[8] = (bytes[8] & 0x3f) | 0x80;
    const hex = Array.from(bytes, (b) => b.toString(16).padStart(2, '0')).join('');
    return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
  }

  function selectedPlatforms() {
    return Object.keys(PLATFORM_INPUTS).filter((platform) => $(PLATFORM_INPUTS[platform]).checked);
  }

  function selectedMedia() {
    const id = $('htLiveMediaId').value;
    return mediaItems.find((item) => item.id === id) || null;
  }

  function setNotes(notes) {
    const host = $('htLiveBridgeNote');
    host.replaceChildren();
    notes.forEach((text) => {
      const line = document.createElement('p');
      line.textContent = text;
      host.appendChild(line);
    });
    host.hidden = notes.length === 0;
  }

  function renderMediaOptions(keepValue) {
    const select = $('htLiveMediaId');
    const wanted = keepValue === undefined ? select.value : keepValue;
    select.replaceChildren();
    const none = document.createElement('option');
    none.value = '';
    none.textContent = mediaItems.length ? 'بدون وسائط (منشور نصي على Facebook فقط)' : 'لا توجد وسائط مرفوعة بعد';
    select.appendChild(none);
    mediaItems.forEach((item) => {
      const option = document.createElement('option');
      option.value = item.id;
      option.textContent = `${item.original_filename || 'ملف بدون اسم'} (${item.media_type === 'video' ? 'فيديو' : 'صورة'})`;
      select.appendChild(option);
    });
    select.value = mediaItems.some((item) => item.id === wanted) ? wanted : '';
  }

  /* Copy the open draft into the card. Publish Now sends one text and one media
   * file to every selected platform, so anything the editor holds that this path
   * cannot send is listed as a note instead of being dropped silently. */
  function fillFromEditor() {
    const composer = window.HTStudioComposer;
    if (!composer || typeof composer.snapshot !== 'function') return;
    const snapshot = composer.snapshot();
    const payload = (snapshot && snapshot.payload) || {};
    const variants = payload.variants || {};
    const master = String(payload.master_text || '').trim();
    let targets = (payload.target_platforms || []).filter((platform) => PLATFORM_INPUTS[platform]);
    const notes = [];

    const youtube = variants.youtube || {};
    const facebook = variants.facebook || {};
    const instagram = variants.instagram || {};
    const media = payload.media || {};

    if (targets.includes('instagram') && instagram.post_type === 'carousel') {
      targets = targets.filter((platform) => platform !== 'instagram');
      notes.push('Instagram Carousel غير مدعوم في النشر الفوري؛ أُزيل Instagram من التحديد.');
    }
    Object.keys(PLATFORM_INPUTS).forEach((platform) => {
      $(PLATFORM_INPUTS[platform]).checked = targets.includes(platform);
    });

    const texts = {
      youtube: String(youtube.description || master || '').trim(),
      facebook: String(facebook.message || master || '').trim(),
      instagram: String(instagram.caption || master || '').trim(),
    };
    const distinct = [...new Set(targets.map((platform) => texts[platform]).filter(Boolean))];
    let caption = distinct.length === 1 ? distinct[0] : master || distinct[0] || '';
    if (distinct.length > 1) {
      notes.push('نصوص المنصات مختلفة في المحرر، والنشر الفوري يرسل نصاً واحداً لكل المنصات المحددة. راجع النص هنا، أو انشر كل منصة على حدة.');
    }
    const hashtags = Array.isArray(instagram.hashtags) ? instagram.hashtags.filter(Boolean) : [];
    if (targets.includes('instagram') && hashtags.length) {
      if (targets.length === 1) {
        caption = `${caption}\n\n${hashtags.map((tag) => `#${String(tag).replace(/^#/, '')}`).join(' ')}`.trim();
      } else {
        notes.push('هاشتاغات Instagram الإضافية لا تُضاف عند النشر على أكثر من منصة؛ أضفها إلى النص إن أردتها.');
      }
    }
    $('htLiveCaption').value = caption;
    $('htLiveTitle').value = targets.includes('youtube') ? String(youtube.title || '') : '';

    if (targets.includes('youtube') && PRIVACY_LABELS[youtube.privacy_status]) $('htYtPrivacy').value = youtube.privacy_status;
    if (targets.includes('facebook') && FB_TYPE_LABELS[facebook.post_type]) $('htFbType').value = facebook.post_type;
    if (targets.includes('instagram')) {
      if (instagram.post_type === 'feed' && media.media_type === 'image') {
        $('htIgType').value = 'image';
      } else {
        $('htIgType').value = 'reel';
        if (instagram.post_type === 'feed' && media.media_type === 'video') {
          notes.push('فيديو Instagram يُنشر كـReel في النشر الفوري.');
        }
      }
    }

    const assetId = typeof media.asset_id === 'string' ? media.asset_id : '';
    renderMediaOptions(assetId);
    if (assetId && $('htLiveMediaId').value !== assetId) {
      notes.push('وسيط المسودة غير موجود في مكتبة الوسائط الجاهزة؛ اختر ملفاً من القائمة.');
    }
    if (targets.includes('facebook') && (facebook.link_url || facebook.first_comment)) {
      notes.push('رابط Facebook والتعليق الأول لا يُرسلان في النشر الفوري.');
    }
    if (targets.includes('youtube') && Array.isArray(youtube.tags) && youtube.tags.length) {
      notes.push('الكلمات المفتاحية لـYouTube لا تُرسل في النشر الفوري.');
    }
    setNotes(notes);
    updateCaptionCount();
  }

  function updateCaptionCount() {
    $('htLiveCaptionCount').textContent = String($('htLiveCaption').value.trim().length);
  }

  /* Checks that would otherwise only fail on one platform after another one
   * has already published. Returns a list of Arabic problems; empty means go. */
  function validateSelection(platforms) {
    const problems = [];
    const media = selectedMedia();
    const caption = $('htLiveCaption').value.trim();
    const fbType = $('htFbType').value;
    const igType = $('htIgType').value;
    const needs = (label, kind) => {
      if (!media) problems.push(`${label} يحتاج ${kind === 'video' ? 'ملف فيديو' : 'ملف صورة'}؛ اختر وسيطاً من القائمة.`);
      else if (media.media_type !== kind) problems.push(`${label} يحتاج ${kind === 'video' ? 'فيديو' : 'صورة'}، والوسيط المختار ${media.media_type === 'video' ? 'فيديو' : 'صورة'}.`);
    };
    if (platforms.includes('youtube')) needs('YouTube', 'video');
    if (platforms.includes('facebook')) {
      if (fbType === 'text') {
        if (!caption) problems.push('المنشور النصي على Facebook يحتاج نصاً.');
      } else {
        needs(`Facebook (${FB_TYPE_LABELS[fbType]})`, fbType === 'photo' ? 'image' : 'video');
      }
    }
    if (platforms.includes('instagram')) needs(`Instagram (${IG_TYPE_LABELS[igType]})`, igType === 'image' ? 'image' : 'video');
    return problems;
  }

  function describePublish(platforms) {
    const parts = platforms.map((platform) => {
      if (platform === 'youtube') return `YouTube (${PRIVACY_LABELS[$('htYtPrivacy').value]})`;
      if (platform === 'facebook') return `Facebook (${FB_TYPE_LABELS[$('htFbType').value]})`;
      return `Instagram (${IG_TYPE_LABELS[$('htIgType').value]})`;
    });
    const media = selectedMedia();
    const caption = $('htLiveCaption').value.trim();
    const excerpt = caption.length > 140 ? `${caption.slice(0, 139)}…` : caption;
    return [
      `سيُنشر الآن فعلياً على: ${parts.join('، ')}.`,
      `الوسيط: ${media ? media.original_filename || 'ملف بدون اسم' : 'بدون وسائط'}`,
      `النص: ${excerpt || '(بدون نص)'}`,
      'لا يمكن التراجع عن النشر من هذه اللوحة.',
    ].join('\n');
  }

  function resultLine(text, className) {
    const line = document.createElement('div');
    line.className = `ht-live-result-item ${className}`;
    line.textContent = text;
    return line;
  }

  function renderResults(data) {
    const box = $('htLiveResults');
    box.replaceChildren();
    if (data.duplicate_prevented) {
      box.appendChild(resultLine('هذه نتيجة الطلب السابق نفسه؛ لم يُنشر شيء جديد الآن.', 'notice'));
    }
    (Array.isArray(data.results) ? data.results : []).forEach((row) => {
      const published = row.status === 'published';
      const line = resultLine('', published ? 'published' : 'failed');
      const name = document.createElement('strong');
      name.textContent = PLATFORM_LABELS[row.platform] || String(row.platform || '');
      line.append(name, document.createTextNode(`: ${row.detail || (published ? 'تم النشر.' : 'لم يكتمل النشر.')}`));
      if (published && typeof row.url === 'string' && row.url.startsWith('https://')) {
        const link = document.createElement('a');
        link.href = row.url;
        link.target = '_blank';
        link.rel = 'noopener noreferrer';
        link.textContent = 'فتح المنشور';
        line.append(document.createTextNode(' · '), link);
      }
      box.appendChild(line);
    });
  }

  /* The server recorded this request but no result reached the browser (restart,
   * timeout, or the first attempt is still running). Never auto-retry: the owner
   * checks the platforms, then explicitly releases the card for a new request. */
  function renderInFlight(message) {
    const box = $('htLiveResults');
    box.replaceChildren();
    box.appendChild(resultLine(message, 'failed'));
    box.appendChild(resultLine(
      'افتح المنصات وتحقق أولاً. إن ظهر المنشور فلا تُعد المحاولة. إن لم يظهر بعد بضع دقائق، يمكنك إرسال طلب جديد.',
      'notice'
    ));
    const release = document.createElement('button');
    release.type = 'button';
    release.className = 'secondary ht-live-release';
    release.textContent = 'تحققتُ ولم يُنشر — إرسال طلب جديد';
    release.addEventListener('click', async () => {
      const accepted = typeof window.htConfirm === 'function' && await window.htConfirm(
        'تأكد من المنصات نفسها قبل المتابعة. إن كان المنشور قد ظهر فعلاً فسيؤدي الطلب الجديد إلى نشره مرة ثانية.',
        { title: 'إرسال طلب نشر جديد', confirmText: 'تحققتُ، أرسل طلباً جديداً', cancelText: 'إلغاء', danger: true }
      );
      if (accepted !== true) return;
      pendingPublish = null;
      box.replaceChildren(resultLine('أُفرج عن الطلب السابق. فعّل مربع التأكيد واضغط «نشر الآن» لإرسال طلب جديد.', 'notice'));
    });
    box.appendChild(release);
  }

  async function publishNow() {
    const button = $('htLivePublishBtn');
    const platforms = selectedPlatforms();
    if (!platforms.length) { notify('اختر منصة واحدة على الأقل.', 'error'); return; }
    if (!$('htLiveConfirm').checked) { notify('فعّل مربع التأكيد قبل النشر الحي.', 'error'); return; }
    const problems = validateSelection(platforms);
    if (problems.length) { notify(problems.join('\n'), 'error'); return; }
    const composer = window.HTStudioComposer;
    if (!composer || typeof composer.requestApi !== 'function') { notify('واجهة الاستوديو غير جاهزة بعد؛ أعد تحميل الصفحة.', 'error'); return; }

    const accepted = typeof window.htConfirm === 'function' && await window.htConfirm(describePublish(platforms), {
      title: 'تأكيد النشر الحي', confirmText: 'نشر الآن', cancelText: 'تراجع', danger: true,
    });
    if (accepted !== true) return;

    const request = {
      platforms,
      title: $('htLiveTitle').value.trim(),
      caption: $('htLiveCaption').value.trim(),
      media_asset_id: $('htLiveMediaId').value || null,
      youtube_privacy_status: $('htYtPrivacy').value,
      facebook_post_type: $('htFbType').value,
      instagram_post_type: $('htIgType').value,
      confirm_live: true,
    };
    const signature = JSON.stringify(request);
    pendingPublish = reserveIdempotencyKey(pendingPublish, signature, newIdempotencyKey);

    button.disabled = true;
    const notice = loadingNotice('جارٍ النشر الحي على المنصات المحددة… قد يستغرق الفيديو دقيقة أو أكثر.');
    try {
      const data = await composer.requestApi('/api/v1/studio/publish-now', {
        method: 'POST',
        body: JSON.stringify({ ...request, idempotency_key: pendingPublish.key }),
      });
      pendingPublish = null;
      renderResults(data);
      if (data.status === 'published') {
        notice.update('تم النشر بنجاح على جميع المنصات المحددة ✓', 'success', 6000);
      } else if (data.status === 'partial') {
        (data.results || []).forEach((row) => {
          if (row.status === 'published' && PLATFORM_INPUTS[row.platform]) $(PLATFORM_INPUTS[row.platform]).checked = false;
        });
        $('htLiveFollowEditor').checked = false;
        notice.update('نُشر جزئياً. أُزيل تحديد المنصات التي نُشر عليها؛ راجع السبب ثم أعد المحاولة للمنصات المتبقية فقط.', 'warning', 9000);
      } else {
        notice.update('لم يكتمل النشر — راجع رسالة كل منصة بالأسفل.', 'error', 8000);
      }
    } catch (error) {
      const status = Number(error && error.status) || 0;
      const message = (error && error.message) || 'تعذّر تنفيذ النشر الحي.';
      const outcome = classifyPublishFailure(error);
      if (outcome === 'in_flight') {
        // Recorded on the server without a result we can trust: never retry blindly.
        renderInFlight(message);
        notice.update('هذا الطلب مسجّل ولم تصل نتيجته — تحقق من المنصات قبل أي محاولة جديدة.', 'warning', 9000);
      } else if (outcome === 'nothing_sent') {
        // Rejected before anything was sent to a platform: a later attempt is a new request.
        pendingPublish = null;
        $('htLiveResults').replaceChildren(resultLine(message, 'failed'));
        notice.update(message, 'error', 8000);
      } else {
        // Network failure, proxy timeout or an unnamed server error: the outcome is unknown,
        // so the key is kept and the next press asks for the result of this same request.
        const lost = error instanceof TypeError || status >= 500;
        $('htLiveResults').replaceChildren(
          resultLine(lost ? 'انقطع الاتصال قبل وصول النتيجة، وقد يكون النشر تم فعلاً.' : message, 'failed'),
          resultLine('لا تغيّر شيئاً في هذه البطاقة: فعّل مربع التأكيد واضغط «نشر الآن» مرة أخرى، فيستعلم الخادم عن نتيجة الطلب نفسه دون نشر مكرر.', 'notice')
        );
        notice.update(lost ? 'لم تصل نتيجة النشر — أعد الضغط للاستعلام عنها بأمان.' : message, 'warning', 9000);
      }
    } finally {
      $('htLiveConfirm').checked = false;
      button.disabled = false;
    }
  }

  function mountLivePublishCard() {
    if ($('htLivePublishCard')) return;
    const anchor = $('studio');
    if (!anchor) return;

    const card = document.createElement('section');
    card.id = 'htLivePublishCard';
    card.className = 'ht-live-card';
    card.setAttribute('aria-labelledby', 'htLiveHeading');
    card.innerHTML = `
      <div class="ht-live-head">
        <h3 id="htLiveHeading">النشر الحي المباشر</h3>
        <span class="ht-live-badge">نشر فعلي بتأكيدك</span>
      </div>

      <div class="ht-timing-toggle">
        <button type="button" class="ht-timing-btn active" data-timing="now" aria-pressed="true">نشر الآن فوراً</button>
        <button type="button" class="ht-timing-btn" data-timing="schedule" aria-pressed="false">جدولة لوقت لاحق</button>
      </div>

      <p id="htScheduleHint" class="ht-live-hint" hidden>
        الجدولة تتم من المحرر أعلاه: احفظ المسودة بموعدها وافحص جاهزيتها، ثم اطلب الموافقة من «التقويم» واعتمدها من «العمليات». تُنفَّذ في أوقات برنامج النشر المفعّل في «التقويم».
      </p>

      <div id="htPublishNowFields">
        <div class="ht-live-bridge">
          <label class="ht-live-follow"><input type="checkbox" id="htLiveFollowEditor" checked> مطابقة المسودة المفتوحة في المحرر تلقائياً</label>
          <button type="button" class="secondary" id="htLiveFillFromEditor">تعبئة من المحرر الآن</button>
        </div>
        <div id="htLiveBridgeNote" class="ht-live-note" role="status" aria-live="polite" hidden></div>

        <div class="ht-live-grid" role="group" aria-label="المنصات المستهدفة بالنشر الفوري">
          <label class="ht-platform-check"><input type="checkbox" id="htPubYT"> YouTube</label>
          <label class="ht-platform-check"><input type="checkbox" id="htPubFB"> Facebook</label>
          <label class="ht-platform-check"><input type="checkbox" id="htPubIG"> Instagram</label>
        </div>

        <div class="ht-live-field">
          <label for="htLiveTitle">عنوان الفيديو (YouTube)</label>
          <input id="htLiveTitle" type="text" maxlength="100" placeholder="عنوان الفيديو كما سيظهر على YouTube">
        </div>

        <div class="ht-live-field">
          <label for="htLiveCaption">النص / الوصف (يُرسل لكل المنصات المحددة)</label>
          <textarea id="htLiveCaption" rows="4" placeholder="اكتب نص المنشور هنا…"></textarea>
          <span class="ht-live-count"><span id="htLiveCaptionCount">0</span> حرف · حد Instagram 2200</span>
        </div>

        <div class="ht-live-grid">
          <div class="ht-live-field">
            <label for="htYtPrivacy">خصوصية YouTube</label>
            <select id="htYtPrivacy">
              <option value="private" selected>خاص (موصى به للتجربة)</option>
              <option value="unlisted">غير مدرج</option>
              <option value="public">عام</option>
            </select>
          </div>
          <div class="ht-live-field">
            <label for="htFbType">نوع منشور Facebook</label>
            <select id="htFbType">
              <option value="text" selected>نص فقط</option>
              <option value="photo">صورة</option>
              <option value="video">فيديو</option>
              <option value="reel">Reel</option>
            </select>
          </div>
          <div class="ht-live-field">
            <label for="htIgType">نوع منشور Instagram</label>
            <select id="htIgType">
              <option value="reel" selected>Reel</option>
              <option value="image">صورة</option>
            </select>
          </div>
        </div>

        <div class="ht-live-field">
          <label for="htLiveMediaId">ملف الوسائط (من مكتبة الوسائط في المحرر)</label>
          <select id="htLiveMediaId"><option value="">جارٍ تحميل مكتبة الوسائط…</option></select>
        </div>

        <label class="ht-live-confirm">
          <input type="checkbox" id="htLiveConfirm">
          أؤكد رغبتي في النشر الحي الفوري على المنصات المحددة أعلاه.
        </label>

        <button type="button" class="ht-live-submit" id="htLivePublishBtn">نشر الآن مباشرةً</button>
      </div>

      <div class="ht-live-results" id="htLiveResults" role="status" aria-live="polite"></div>
    `;
    anchor.appendChild(card);

    card.querySelectorAll('.ht-timing-btn').forEach((button) => {
      button.addEventListener('click', () => {
        const isNow = button.dataset.timing === 'now';
        card.querySelectorAll('.ht-timing-btn').forEach((other) => {
          other.classList.toggle('active', other === button);
          other.setAttribute('aria-pressed', String(other === button));
        });
        $('htPublishNowFields').hidden = !isNow;
        $('htScheduleHint').hidden = isNow;
      });
    });

    // A manual edit means the owner has taken over the card: stop following the editor.
    const fields = $('htPublishNowFields');
    const manualEdit = (event) => {
      const id = event.target && event.target.id;
      if (id === 'htLiveFollowEditor' || id === 'htLiveConfirm') return;
      $('htLiveFollowEditor').checked = false;
      if (id === 'htLiveCaption') updateCaptionCount();
    };
    fields.addEventListener('input', manualEdit);
    fields.addEventListener('change', manualEdit);

    $('htLiveFollowEditor').addEventListener('change', (event) => { if (event.target.checked) fillFromEditor(); });
    $('htLiveFillFromEditor').addEventListener('click', () => { $('htLiveFollowEditor').checked = true; fillFromEditor(); });
    $('htLivePublishBtn').addEventListener('click', publishNow);

    document.addEventListener('htstudio:composer-change', () => { if ($('htLiveFollowEditor').checked) fillFromEditor(); });
    document.addEventListener('htstudio:media-library', (event) => {
      mediaItems = Array.isArray(event.detail && event.detail.items) ? event.detail.items : [];
      renderMediaOptions();
      if ($('htLiveFollowEditor').checked) fillFromEditor();
    });

    renderMediaOptions();
    fillFromEditor();
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', mountLivePublishCard);
  } else {
    mountLivePublishCard();
  }
})();
