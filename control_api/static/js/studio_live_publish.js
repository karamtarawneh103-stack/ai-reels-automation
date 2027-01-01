/* HT STUDIO — "Publish Now" from the editor.
 *
 * There is one place to write a post: the editor. This panel sits under it and
 * publishes exactly what the editor holds — each platform's own text, type and
 * the selected media file — after one confirmation that lists what will go out.
 *
 * - Requests go through HTStudioComposer.requestApi (one Supabase client).
 * - Every publish intent carries its own idempotency key. A request whose
 *   outcome is unknown keeps its key, so pressing the button again asks the
 *   server for the recorded result instead of publishing twice.
 */
// prettier-ignore
(() => {
  'use strict';

  const $ = (id) => document.getElementById(id);

  const PLATFORM_LABELS = { youtube: 'YouTube', facebook: 'Facebook', instagram: 'Instagram' };
  const FB_TYPE_LABELS = { text: 'نص', photo: 'صورة', video: 'فيديو', reel: 'Reel' };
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

  /* Turn the editor's snapshot into one Publish Now request.
   * Returns { request, problems, notes, lines }:
   *   problems — reasons the request must not be sent (shown; the button stays disabled);
   *   notes    — things the editor holds that this path does not send;
   *   lines    — one plain-language line per platform for the summary and the confirmation. */
  function buildPublishRequest(snapshot, mediaItems, libraryReady, youtubeChannels) {
    const payload = (snapshot && snapshot.payload) || {};
    const variants = payload.variants || {};
    const media = payload.media || {};
    const master = String(payload.master_text || '').trim();
    const targets = (Array.isArray(payload.target_platforms) ? payload.target_platforms : []).filter((p) => PLATFORM_LABELS[p]);
    const assetId = typeof media.asset_id === 'string' ? media.asset_id : '';
    const asset = (Array.isArray(mediaItems) ? mediaItems : []).find((item) => item.id === assetId) || null;
    const problems = [];
    const notes = [];
    const lines = [];
    const kindLabel = (kind) => (kind === 'video' ? 'فيديو' : 'صورة');
    const needs = (label, kind) => {
      if (assetId && !asset) return; // reported once below
      if (!asset) problems.push(`${label} يحتاج ملف ${kindLabel(kind)} من مكتبة الوسائط.`);
      else if (asset.media_type !== kind) problems.push(`${label} يحتاج ${kindLabel(kind)}، والوسيط المختار ${kindLabel(asset.media_type)}.`);
    };
    const excerpt = (text) => {
      const flat = text.replace(/\s+/g, ' ').trim();
      if (!flat) return 'بدون نص';
      return `«${flat.length > 70 ? `${flat.slice(0, 69)}…` : flat}» (عدد الأحرف: ${text.length})`;
    };
    const request = {
      platforms: targets.slice(),
      title: '',
      caption: master,
      media_asset_id: asset ? asset.id : null,
      youtube_privacy_status: 'private',
      facebook_post_type: 'text',
      instagram_post_type: 'reel',
      confirm_live: true,
    };

    if (!targets.length) problems.push('اختر منصة واحدة على الأقل من «المنصات المستهدفة».');
    if (assetId && !asset) {
      problems.push(libraryReady === false
        ? 'جارٍ تحميل مكتبة الوسائط…'
        : 'وسيط المسودة غير موجود في مكتبة الوسائط الجاهزة؛ اختر ملفاً من المكتبة.');
    }
    if (!assetId && media.has_public_url) notes.push('رابط الوسيط العام لا يُستخدم في النشر الفوري؛ ارفع الملف إلى مكتبة الوسائط.');

    if (targets.includes('youtube')) {
      const youtube = variants.youtube || {};
      const channelId = String(youtube.youtube_channel_id || '').trim();
      const channels = Array.isArray(youtubeChannels) ? youtubeChannels : [];
      const selectedChannel = channels.find((item) => item && item.channel_id === channelId) || null;
      const channelLabel = selectedChannel ? (selectedChannel.account_name || channelId) : (channelId || 'غير محددة');
      const title = String(youtube.title || '').trim();
      const description = String(youtube.description || master).trim();
      const tags = (Array.isArray(youtube.tags) ? youtube.tags : []).map((tag) => String(tag).trim()).filter(Boolean);
      const privacy = PRIVACY_LABELS[youtube.privacy_status] ? youtube.privacy_status : 'private';
      if (!channelId) problems.push('اختر قناة YouTube المستهدفة قبل النشر.');
      if (!title) problems.push('اكتب عنوان فيديو YouTube.');
      else if (title.length > 100) problems.push('عنوان YouTube يتجاوز 100 حرف.');
      if (description.length > 5000) problems.push('وصف YouTube يتجاوز 5000 حرف.');
      if (tags.reduce((total, tag) => total + tag.length, 0) > 500) problems.push('مجموع أطوال الكلمات المفتاحية لـYouTube يتجاوز 500 حرف.');
      needs('YouTube', 'video');
      request.title = title;
      if (channelId) request.youtube_channel_id = channelId;
      request.youtube_privacy_status = privacy;
      request.youtube_description = description;
      if (tags.length) request.youtube_tags = tags;
      lines.push(`YouTube (${channelLabel}) — فيديو ${PRIVACY_LABELS[privacy]} — العنوان «${title || '؟'}» — الوصف ${excerpt(description)}${tags.length ? ` — الكلمات المفتاحية: ${tags.length}` : ''}`);
    }

    if (targets.includes('facebook')) {
      const facebook = variants.facebook || {};
      const type = FB_TYPE_LABELS[facebook.post_type] ? facebook.post_type : 'text';
      const message = String(facebook.message || master).trim();
      if (type === 'text') {
        if (!message && !facebook.link_url) problems.push('المنشور النصي على Facebook يحتاج نصاً أو رابطاً.');
      } else {
        needs(`Facebook (${FB_TYPE_LABELS[type]})`, type === 'photo' ? 'image' : 'video');
      }
      request.facebook_post_type = type;
      request.facebook_message = message;
      let linkNote = '';
      if (facebook.link_url) {
        if (type === 'text') {
          request.facebook_link_url = String(facebook.link_url);
          linkNote = ' — مع الرابط';
        } else {
          notes.push('رابط Facebook يُرفق بالمنشور النصي فقط؛ لن يُرسل مع هذا النوع.');
        }
      }
      if (facebook.first_comment) notes.push('التعليق الأول لا يُضاف في النشر الفوري؛ أضفه يدوياً بعد النشر.');
      lines.push(`Facebook — ${FB_TYPE_LABELS[type]} — ${excerpt(message)}${linkNote}`);
    }

    if (targets.includes('instagram')) {
      const instagram = variants.instagram || {};
      let caption = String(instagram.caption || master).trim();
      const lower = caption.toLocaleLowerCase();
      const extra = (Array.isArray(instagram.hashtags) ? instagram.hashtags : [])
        .map((tag) => String(tag).trim().replace(/^#/, ''))
        .filter((tag) => tag && !lower.includes(`#${tag.toLocaleLowerCase()}`));
      if (extra.length) caption = `${caption}\n\n${extra.map((tag) => `#${tag}`).join(' ')}`.trim();
      if (instagram.post_type === 'carousel') {
        problems.push('Instagram Carousel غير مدعوم في النشر حالياً؛ اختر Reel أو صورة، أو أزل Instagram من المنصات.');
        lines.push('Instagram — Carousel (غير مدعوم)');
      } else {
        const type = instagram.post_type === 'feed' && (!asset || asset.media_type === 'image') ? 'image' : 'reel';
        needs(`Instagram (${type === 'image' ? 'صورة' : 'Reel'})`, type === 'image' ? 'image' : 'video');
        if (instagram.post_type === 'feed' && type === 'reel') notes.push('فيديو Instagram يُنشر كـReel.');
        if (caption.length > 2200) problems.push('نص Instagram مع الهاشتاغات يتجاوز 2200 حرف.');
        request.instagram_post_type = type;
        request.instagram_caption = caption;
        lines.push(`Instagram — ${type === 'image' ? 'صورة' : 'Reel'} — ${excerpt(caption)}${extra.length ? ` — هاشتاغات مضافة: ${extra.length}` : ''}`);
      }
    }

    if (!request.caption) {
      request.caption = request.facebook_message || request.instagram_caption || request.youtube_description || '';
    }
    if (targets.length) {
      lines.push(asset ? `الوسيط: ${asset.original_filename || 'ملف بدون اسم'} (${kindLabel(asset.media_type)})` : 'الوسيط: بدون وسائط');
    }
    return { request, problems, notes, lines };
  }
  // end of publish decision helpers

  let mediaItems = [];
  let libraryReady = false;
  // { key, signature }: kept while the outcome of the last request is unknown.
  let pendingPublish = null;
  let publishing = false;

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

  function currentPlan() {
    const composer = window.HTStudioComposer;
    const snapshot = composer && typeof composer.snapshot === 'function' ? composer.snapshot() : null;
    const ytChannels = composer && typeof composer.getYoutubeChannels === 'function' ? composer.getYoutubeChannels() : [];
    return buildPublishRequest(snapshot, mediaItems, libraryReady, ytChannels);
  }

  function fillList(host, items) {
    const isSummary = host.tagName === 'UL';
    host.replaceChildren();
    items.forEach((text) => {
      const line = document.createElement(isSummary ? 'li' : 'p');
      const cut = isSummary ? text.indexOf(' — ') : -1;
      if (cut > 0) {
        // "Platform — details": the platform name leads the line in bold.
        const name = document.createElement('strong');
        name.textContent = text.slice(0, cut);
        line.append(name, document.createTextNode(text.slice(cut)));
      } else {
        line.textContent = text;
      }
      host.appendChild(line);
    });
    host.hidden = items.length === 0;
  }

  /* Keep the summary in step with the editor, so the owner sees what the button would send. */
  function refresh() {
    if (!$('htLivePublishCard')) return;
    const plan = currentPlan();
    fillList($('htLiveSummary'), plan.lines);
    fillList($('htLiveProblems'), plan.problems);
    fillList($('htLiveBridgeNote'), plan.notes);
    $('htLivePublishBtn').disabled = publishing || plan.problems.length > 0;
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

  /* After a partial result the platforms that already published leave the editor's
   * targets, so a second press cannot publish to them again. */
  function untargetPublished(results) {
    (Array.isArray(results) ? results : []).forEach((row) => {
      if (row.status !== 'published' || !PLATFORM_LABELS[row.platform]) return;
      const input = document.querySelector(`input[name="studioPlatform"][value="${row.platform}"]`);
      if (input && input.checked) {
        input.checked = false;
        input.dispatchEvent(new Event('change', { bubbles: true }));
      }
    });
  }

  /* The server recorded this request but no result reached the browser (restart,
   * timeout, or the first attempt is still running). Never auto-retry: the owner
   * checks the platforms, then explicitly releases the panel for a new request. */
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
      box.replaceChildren(resultLine('أُفرج عن الطلب السابق. اضغط «نشر الآن» لإرسال طلب جديد.', 'notice'));
    });
    box.appendChild(release);
  }

  async function publishNow() {
    if (publishing) return;
    const composer = window.HTStudioComposer;
    if (!composer || typeof composer.requestApi !== 'function') { notify('واجهة الاستوديو غير جاهزة بعد؛ أعد تحميل الصفحة.', 'error'); return; }
    const plan = currentPlan();
    if (plan.problems.length) { notify(plan.problems.join('\n'), 'error'); refresh(); return; }

    const summary = ['سيُنشر الآن فعلياً:', ...plan.lines.map((line) => `• ${line}`)];
    if (plan.notes.length) summary.push('', ...plan.notes.map((note) => `تنبيه: ${note}`));
    summary.push('', 'لا يمكن التراجع عن النشر من هذه اللوحة.');
    const accepted = typeof window.htConfirm === 'function' && await window.htConfirm(summary.join('\n'), {
      title: 'تأكيد النشر الحي', confirmText: 'نشر الآن', cancelText: 'تراجع', danger: true,
    });
    if (accepted !== true) return;

    // What was confirmed is what is sent, even if the editor changed while the dialog was open.
    const request = plan.request;
    const signature = JSON.stringify(request);
    pendingPublish = reserveIdempotencyKey(pendingPublish, signature, newIdempotencyKey);

    publishing = true;
    $('htLivePublishBtn').disabled = true;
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
        untargetPublished(data.results);
        notice.update('نُشر جزئياً. أُزيلت من «المنصات المستهدفة» المنصات التي نُشر عليها؛ راجع السبب ثم أعد المحاولة للمتبقية فقط.', 'warning', 9000);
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
          resultLine('لا تغيّر شيئاً في المحرر: اضغط «نشر الآن» مرة أخرى، فيستعلم الخادم عن نتيجة الطلب نفسه دون نشر مكرر.', 'notice')
        );
        notice.update(lost ? 'لم تصل نتيجة النشر — أعد الضغط للاستعلام عنها بأمان.' : message, 'warning', 9000);
      }
    } finally {
      publishing = false;
      refresh();
    }
  }

  function mountPublishPanel() {
    if ($('htLivePublishCard')) return;
    const mount = $('studioLivePublishMount');
    const anchor = $('studioPreflightResult');
    if (!mount && !anchor) return;

    const card = document.createElement('section');
    card.id = 'htLivePublishCard';
    card.className = 'ht-live-card';
    card.setAttribute('aria-labelledby', 'htLiveHeading');
    card.innerHTML = `
      <div class="ht-live-head">
        <h3 id="htLiveHeading">نشر الآن</h3>
        <span class="ht-live-badge">نشر فعلي بتأكيدك</span>
      </div>
      <p class="ht-live-hint">يُنشر ما في المحرر أعلاه كما هو: نص كل منصة ونوعها والوسيط المختار. للجدولة احفظ المسودة بموعدها وافحص جاهزيتها، ثم اطلب الموافقة من «التقويم».</p>
      <ul id="htLiveSummary" class="ht-live-summary" aria-label="ما سيُنشر" hidden></ul>
      <div id="htLiveProblems" class="ht-live-note is-blocking" role="status" aria-live="polite" hidden></div>
      <div id="htLiveBridgeNote" class="ht-live-note" role="status" aria-live="polite" hidden></div>
      <button type="button" class="ht-live-submit" id="htLivePublishBtn" disabled>نشر الآن</button>
      <div class="ht-live-results" id="htLiveResults" role="status" aria-live="polite"></div>
    `;
    if (mount) {
      mount.appendChild(card);
    } else {
      anchor.insertAdjacentElement('afterend', card);
    }

    $('htLivePublishBtn').addEventListener('click', publishNow);
    document.addEventListener('htstudio:composer-change', refresh);
    document.addEventListener('htstudio:media-library', (event) => {
      mediaItems = Array.isArray(event.detail && event.detail.items) ? event.detail.items : [];
      libraryReady = true;
      refresh();
    });
    refresh();
  }

  window.HTStudioLivePublish = { buildPlan: (snapshot, mediaItems, libraryReady, youtubeChannels) => buildPublishRequest(snapshot, mediaItems, libraryReady, Array.isArray(youtubeChannels) ? youtubeChannels : window.HTStudioComposer?.getYoutubeChannels?.()) };

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', mountPublishPanel);
  } else {
    mountPublishPanel();
  }
})();
