/* HT STUDIO — growth analytics screen.
 *
 * Answers one question: which content brought new followers. The numbers are read
 * from the platforms when the screen opens (GET /api/v1/analytics/growth) and are
 * kept only in this page's memory until the owner signs out.
 *
 * - A rate is shown only for a video with enough views to mean something; the
 *   server decides that, the screen never invents a figure.
 * - Requests go through HTStudioComposer.requestApi (one Supabase client).
 * - Everything is built with textContent; nothing from a platform is parsed as HTML.
 */
(() => {
  'use strict';

  const $ = (id) => document.getElementById(id);
  const ROUTE = '/api/v1/analytics/growth';
  const PLATFORM_LABELS = { youtube: 'YouTube', facebook: 'Facebook', instagram: 'Instagram' };
  // Shown as written by each platform's consent screen, so the owner can recognise it.
  const PERMISSION_LABELS = {
    'https://www.googleapis.com/auth/yt-analytics.readonly': 'yt-analytics.readonly',
  };

  /* ---- pure helpers (covered by tests/analytics_runtime_test.js) ---- */

  function formatCount(value) {
    const number = Number(value);
    return Number.isFinite(number) ? Math.round(number).toLocaleString('en-US') : '—';
  }

  // Headline figures: exact below 10,000, then 12.9K / 4.2M.
  function compactCount(value) {
    const number = Number(value);
    if (!Number.isFinite(number)) return '—';
    if (Math.abs(number) < 10000) return formatCount(number);
    return new Intl.NumberFormat('en-US', { notation: 'compact', maximumFractionDigits: 1 }).format(number);
  }

  function signedCount(value) {
    const number = Math.round(Number(value) || 0);
    if (number > 0) return '+' + formatCount(number);
    if (number < 0) return '−' + formatCount(-number);
    return '0';
  }

  function formatRate(value) {
    if (value === null || value === undefined || value === '') return '—';
    const number = Number(value);
    if (!Number.isFinite(number)) return '—';
    return number.toLocaleString('en-US', { maximumFractionDigits: number < 10 ? 2 : 1 });
  }

  function videoName(video) {
    return String((video && video.title) || '').trim() || 'مقطع بلا عنوان متاح';
  }

  // Videos with a rate first, best rate on top; the rest follow by views.
  function orderVideos(videos) {
    const list = Array.isArray(videos) ? videos.slice() : [];
    const rated = (video) =>
      Boolean(video && video.enough_data && Number.isFinite(Number(video.subscribers_per_1000_views)));
    return list.sort((a, b) => {
      if (rated(a) !== rated(b)) return rated(a) ? -1 : 1;
      if (rated(a)) {
        const byRate = Number(b.subscribers_per_1000_views) - Number(a.subscribers_per_1000_views);
        if (byRate) return byRate;
      }
      return (Number(b.views) || 0) - (Number(a.views) || 0);
    });
  }

  // Bar length for a rate, against the best rate in the list.
  function rateShare(video, best) {
    const rate = Number(video && video.subscribers_per_1000_views);
    if (!video || !video.enough_data || !Number.isFinite(rate) || !(best > 0)) return 0;
    return Math.max(0, Math.min(1, rate / best));
  }

  // The one sentence the screen leads with, or why there is none.
  function leadFinding(report) {
    const videos = Array.isArray(report && report.videos) ? report.videos : [];
    const minimumViews = Number(report && report.minimum_views_for_rate) || 0;
    const minimumVideos = Number(report && report.minimum_videos_for_ranking) || 0;
    if (!videos.length) return { ready: false, text: 'لا مشاهدات مسجلة للمقاطع في هذه الفترة.' };
    if (!report.ranking_ready) {
      const available = videos.filter((video) => video.enough_data).length;
      return {
        ready: false,
        text:
          'لا تكفي بيانات الفترة للمقارنة بين المقاطع. المطلوب: ' +
          minimumVideos +
          ' مقاطع على الأقل، لكل منها ' +
          formatCount(minimumViews) +
          ' مشاهدة فأكثر. المتوفر: ' +
          available +
          '.',
      };
    }
    const ordered = orderVideos(videos);
    const best = ordered[0];
    const mostViewed = videos
      .filter((video) => video.enough_data)
      .sort((a, b) => (Number(b.views) || 0) - (Number(a.views) || 0))[0];
    let text =
      'الأعلى جلباً للمشتركين: «' +
      videoName(best) +
      '». معدل المشتركين الجدد لكل 1000 مشاهدة: ' +
      formatRate(best.subscribers_per_1000_views) +
      '.';
    if (mostViewed && mostViewed.video_id !== best.video_id) {
      text +=
        ' الأكثر مشاهدة «' +
        videoName(mostViewed) +
        '» معدله ' +
        formatRate(mostViewed.subscribers_per_1000_views) +
        '.';
    }
    return { ready: true, text };
  }

  function permissionName(scope) {
    return PERMISSION_LABELS[scope] || String(scope || '');
  }

  // What stands between a platform and its numbers, in the owner's words.
  function platformMessage(platform, state) {
    const label = PLATFORM_LABELS[platform] || platform;
    const status = String((state && state.status) || '');
    const missing = Array.isArray(state && state.missing) ? state.missing.map(permissionName).join('، ') : '';
    if (status === 'not_connected') {
      return { text: 'لا يوجد حساب ' + label + ' مرتبط. اربطه من «الحسابات».', accounts: true };
    }
    if (status === 'needs_permission') {
      if (
        platform === 'facebook' &&
        (state.grant_via === 'meta_app' || (Array.isArray(state.missing) && state.missing.includes('read_insights')))
      ) {
        return {
          text: 'الحساب مرتبط، لكن إحصاءات صفحة Facebook غير متاحة: صلاحية read_insights غير مفعّلة في تطبيق Meta، وإعادة الربط لا تضيفها.',
          accounts: false,
        };
      }
      const lead = 'الحساب مرتبط، لكن صلاحية الإحصاءات (' + missing + ') غير ممنوحة.';
      if (state.grant_via === 'login_configuration') {
        return {
          text:
            lead +
            ' تُضاف هذه الصلاحية أولاً إلى إعداد تسجيل الدخول في لوحة تطبيق Meta، ثم يُعاد ربط الحساب من «الحسابات».',
          accounts: false,
        };
      }
      return { text: lead + ' أعد ربط ' + label + ' من «الحسابات» ووافق عليها.', accounts: true };
    }
    if (status === 'setup_required') {
      return {
        text:
          'خدمة YouTube Analytics API غير مفعّلة في مشروع Google Cloud الذي تسجّل المنصة الدخول إلى YouTube من خلاله. ' +
          'تُفعَّل من Google Cloud Console: APIs & Services ← Library ← YouTube Analytics API ← Enable، ثم اضغط «تحديث» هنا بعد دقائق.',
        accounts: false,
      };
    }
    if (status === 'unavailable' && state.error_code === 'youtube_analytics_denied') {
      return {
        text: 'YouTube رفض طلب تحليلات هذه القناة (403) مع أن الصلاحية ممنوحة. أعد المحاولة بعد قليل، وإن تكرر فالسبب مسجّل في سجل الخادم.',
        accounts: false,
      };
    }
    if (status === 'reconnect_required') {
      return { text: 'انتهت صلاحية اتصال ' + label + ' وتعذر تجديده. أعد ربط الحساب من «الحسابات».', accounts: true };
    }
    if (status === 'not_built') {
      return {
        text: 'صلاحية الإحصاءات ممنوحة. أرقام ' + label + ' تُضاف إلى هذه الصفحة في خطوة لاحقة.',
        accounts: false,
      };
    }
    return { text: 'تعذر جلب أرقام ' + label + ' الآن. أعد المحاولة بعد قليل.', accounts: false };
  }

  /* ---- rendering ---- */

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  function ltr(text, className) {
    const node = el('span', className, text);
    node.dir = 'ltr';
    return node;
  }

  function kpi(label, value, note, hero) {
    const tile = el('div', 'analytics-kpi' + (hero ? ' is-hero' : ''));
    tile.append(el('span', 'analytics-kpi-label', label), ltr(value, 'analytics-kpi-value'));
    if (note) tile.append(el('span', 'analytics-kpi-note', note));
    return tile;
  }

  function cardHead(platform, accountName) {
    const head = el('header', 'analytics-card-head');
    head.append(el('h3', '', PLATFORM_LABELS[platform] || platform));
    if (accountName) head.append(el('span', 'analytics-account', accountName));
    return head;
  }

  function statusCard(platform, state) {
    const card = el('article', 'analytics-card is-status');
    card.dataset.platform = platform;
    card.dataset.status = String((state && state.status) || 'unavailable');
    const message = platformMessage(platform, state);
    card.append(cardHead(platform, ''), el('p', 'analytics-status', message.text));
    if (message.accounts) {
      const link = el('a', 'analytics-link', 'فتح «الحسابات»');
      link.href = '#accounts';
      card.append(link);
    }
    return card;
  }

  function videoRow(video, best) {
    const row = document.createElement('tr');
    row.dataset.videoId = video.video_id;

    const title = el('th', 'analytics-video');
    title.scope = 'row';
    const link = el('a', '', videoName(video));
    link.href = 'https://youtu.be/' + encodeURIComponent(video.video_id);
    link.target = '_blank';
    link.rel = 'noopener noreferrer';
    title.append(link);
    if (video.published_at) title.append(ltr(String(video.published_at).slice(0, 10), 'analytics-video-date'));

    const views = el('td', 'analytics-number');
    views.dataset.label = 'المشاهدات';
    views.append(ltr(formatCount(video.views)));

    const gained = el('td', 'analytics-number');
    gained.dataset.label = 'مشتركون جدد';
    gained.append(ltr(formatCount(video.subscribers_gained)));

    const rate = el('td', 'analytics-rate');
    rate.dataset.label = 'لكل 1000 مشاهدة';
    if (video.enough_data) {
      const track = el('span', 'analytics-bar');
      const share = rateShare(video, best);
      if (share > 0) {
        // a rate of zero draws no mark
        const fill = el('span', 'analytics-bar-fill');
        fill.style.inlineSize = (share * 100).toFixed(1) + '%';
        track.append(fill);
      }
      track.setAttribute('aria-hidden', 'true');
      rate.append(ltr(formatRate(video.subscribers_per_1000_views), 'analytics-rate-value'), track);
      rate.title = 'المشتركون الجدد لكل 1000 مشاهدة: ' + formatRate(video.subscribers_per_1000_views);
    } else {
      rate.append(el('span', 'analytics-rate-value', '—'), el('small', '', 'مشاهدات قليلة'));
    }

    const watched = el('td', 'analytics-number analytics-watched');
    watched.dataset.label = 'متوسط نسبة المشاهدة';
    const watchedText = formatRate(video.average_view_percent);
    watched.append(ltr(watchedText === '—' ? watchedText : watchedText + '%'));

    row.append(title, views, gained, rate, watched);
    return row;
  }

  function videoTable(report) {
    const videos = orderVideos(report.videos);
    const best = videos.length && videos[0].enough_data ? Number(videos[0].subscribers_per_1000_views) : 0;
    const wrap = el('div', 'analytics-table-wrap');
    const table = el('table', 'analytics-table');
    table.append(el('caption', '', 'مقاطع الفترة مرتبة بعدد المشتركين الجدد لكل 1000 مشاهدة'));
    const head = document.createElement('thead');
    const headRow = document.createElement('tr');
    ['المقطع', 'المشاهدات', 'مشتركون جدد', 'لكل 1000 مشاهدة', 'متوسط نسبة المشاهدة'].forEach((label) => {
      const cell = el('th', '', label);
      cell.scope = 'col';
      headRow.append(cell);
    });
    head.append(headRow);
    const body = document.createElement('tbody');
    videos.forEach((video) => body.append(videoRow(video, best)));
    table.append(head, body);
    wrap.append(table);
    return wrap;
  }

  function youtubeCard(state) {
    if (!state || state.status !== 'ok') return statusCard('youtube', state);
    const summary = state.summary || {};
    const card = el('article', 'analytics-card');
    card.dataset.platform = 'youtube';
    card.dataset.status = 'ok';

    const head = cardHead('youtube', state.account_name);
    if (state.period) {
      const period = el('span', 'analytics-period', 'الفترة: ');
      period.append(ltr(state.period.start), document.createTextNode(' إلى '), ltr(state.period.end));
      head.append(period);
    }

    const kpis = el('div', 'analytics-kpis');
    kpis.append(
      kpi(
        'مشتركون جدد',
        compactCount(summary.subscribers_gained),
        'الصافي ' +
          signedCount(summary.net_subscribers) +
          ' · إلغاءات الاشتراك ' +
          formatCount(summary.subscribers_lost),
        true,
      ),
      kpi('المشاهدات', compactCount(summary.views)),
      kpi('دقائق المشاهدة', compactCount(summary.watch_minutes)),
    );
    const outsideShare = formatRate(summary.non_subscriber_view_share);
    if (outsideShare !== '—') kpis.append(kpi('مشاهدات من غير المشتركين', outsideShare + '%'));

    const finding = leadFinding(state);
    card.append(head, kpis, el('p', 'analytics-finding' + (finding.ready ? ' is-ready' : ''), finding.text));
    if (Array.isArray(state.videos) && state.videos.length) {
      card.append(
        videoTable(state),
        el(
          'p',
          'analytics-footnote',
          'YouTube ينسب المشترك الجديد إلى المقطع الذي اشترك المشاهد من صفحته فقط، ' +
            'فمجموع المقاطع قد يقلّ عن إجمالي القناة. تُعرض أعلى 50 مقطعاً مشاهدةً في الفترة، ولا يظهر المعدل لمقطع دون ' +
            formatCount(state.minimum_views_for_rate) +
            ' مشاهدة.',
        ),
      );
    }
    return card;
  }

  /* ---- state ---- */

  let days = 28;
  let requestToken = 0;
  let loadingDays = null;
  const cache = new Map();

  function setBusy(busy) {
    const panel = document.querySelector('.analytics-panel');
    if (panel) panel.setAttribute('aria-busy', busy ? 'true' : 'false');
    if ($('analyticsRefresh')) $('analyticsRefresh').disabled = busy;
  }

  function render(entry) {
    const body = $('analyticsBody');
    if (!body) return;
    const platforms = (entry.result && entry.result.platforms) || {};
    const stamp = el('p', 'analytics-stamp', 'قُرئت الأرقام من المنصات الساعة ');
    stamp.append(
      ltr(entry.at.toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit' })),
      document.createTextNode('.'),
    );
    body.replaceChildren(
      youtubeCard(platforms.youtube),
      statusCard('facebook', platforms.facebook),
      statusCard('instagram', platforms.instagram),
      stamp,
    );
  }

  async function load(force) {
    const body = $('analyticsBody');
    if (!body || !window.HTStudioComposer || typeof window.HTStudioComposer.requestApi !== 'function') return;
    if (!force && cache.has(days)) {
      render(cache.get(days));
      return;
    }
    if (!force && loadingDays === days) return;
    const mine = ++requestToken;
    const wanted = days;
    loadingDays = wanted;
    setBusy(true);
    body.replaceChildren(el('div', 'empty', 'جارٍ قراءة الأرقام من المنصات…'));
    try {
      const result = await window.HTStudioComposer.requestApi(ROUTE + '?days=' + wanted);
      if (mine !== requestToken) return;
      cache.set(wanted, { result, at: new Date() });
      render(cache.get(wanted));
    } catch (error) {
      if (mine !== requestToken) return;
      const failure = el('div', 'analytics-error');
      failure.setAttribute('role', 'alert');
      failure.textContent = (error && error.message) || 'تعذر تحميل التحليلات.';
      body.replaceChildren(failure);
    } finally {
      if (mine === requestToken) {
        loadingDays = null;
        setBusy(false);
      }
    }
  }

  function selectPeriod(next) {
    if (![7, 28, 90].includes(next)) return;
    days = next;
    document.querySelectorAll('[data-analytics-days]').forEach((button) => {
      const active = Number(button.dataset.analyticsDays) === days;
      button.classList.toggle('is-active', active);
      button.setAttribute('aria-pressed', active ? 'true' : 'false');
    });
    load(false);
  }

  function reset() {
    requestToken++;
    loadingDays = null;
    cache.clear();
    setBusy(false);
    if ($('analyticsBody'))
      $('analyticsBody').replaceChildren(el('div', 'empty', 'تظهر الأرقام هنا بعد تسجيل الدخول.'));
  }

  function init() {
    if (!$('analyticsBody')) return;
    document.querySelectorAll('[data-analytics-days]').forEach((button) => {
      button.addEventListener('click', () => selectPeriod(Number(button.dataset.analyticsDays)));
    });
    if ($('analyticsRefresh')) $('analyticsRefresh').addEventListener('click', () => load(true));
    document.addEventListener('htstudio:workspace', (event) => {
      if (event.detail && event.detail.id === 'analytics' && event.detail.authenticated) load(false);
    });
    document.addEventListener('htstudio:session-cleared', reset);
    const section = $('analytics');
    const signedIn =
      typeof window.HTStudioAuthStatus === 'function' && window.HTStudioAuthStatus().state === 'authenticated';
    if (section && !section.classList.contains('hidden') && signedIn) load(false);
  }

  window.HTStudioAnalytics = {
    formatCount,
    compactCount,
    signedCount,
    formatRate,
    orderVideos,
    rateShare,
    leadFinding,
    platformMessage,
  };

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init);
  else init();
})();
