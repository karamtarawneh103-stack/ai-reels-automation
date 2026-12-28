/* global URL */
(() => {
  'use strict';

  function normalize(payload) {
    const raw = payload && typeof payload === 'object' ? payload : {};
    const source = raw.media && typeof raw.media === 'object' ? raw.media : {};
    const media = {
      media_type: source.media_type || 'none',
      has_public_url: !!source.has_public_url,
    };
    if (typeof source.asset_id === 'string' && source.asset_id) {
      media.asset_id = source.asset_id;
    }
    for (const key of ['mime_type', 'size_mb', 'duration_sec', 'aspect_ratio', 'item_count']) {
      if (source[key] !== null && source[key] !== undefined && source[key] !== '') {
        media[key] = source[key];
      }
    }
    return {
      master_text: typeof raw.master_text === 'string' ? raw.master_text : '',
      target_platforms: Array.isArray(raw.target_platforms) ? [...raw.target_platforms] : [],
      scheduled_for: raw.scheduled_for || null,
      media,
      variants: raw.variants && typeof raw.variants === 'object' ? raw.variants : {},
    };
  }

  function fingerprint(payload, assetUrl) {
    let stableAssetUrl = typeof assetUrl === 'string' ? assetUrl.trim() || null : null;
    if (stableAssetUrl) {
      try {
        const parsed = new URL(stableAssetUrl);
        if (/supabase\.co$/i.test(parsed.hostname) && parsed.pathname.includes('/storage/v1/object/sign/')) {
          stableAssetUrl = null;
        }
      } catch (_err) {
        stableAssetUrl = typeof assetUrl === 'string' ? assetUrl.trim() || null : null;
      }
    }
    const raw = JSON.stringify({ payload: normalize(payload), asset_url: stableAssetUrl });
    let a = 2166136261;
    let b = 0x9e3779b9;
    for (let i = 0; i < raw.length; i++) {
      const code = raw.charCodeAt(i);
      a = Math.imul(a ^ code, 16777619);
      b = Math.imul(b ^ code, 2246822519);
    }
    return (a >>> 0).toString(16).padStart(8, '0') + (b >>> 0).toString(16).padStart(8, '0');
  }

  const UI_V2_STYLES = Object.freeze([
    '/static/css/home_screen_v2.css',
    '/static/css/content_screen_v2.css',
    '/static/css/calendar_screen_v2.css',
    '/static/css/analytics_screen_v2.css',
    '/static/css/accounts_screen_v2.css',
  ]);

  const UI_V2_SCRIPTS = Object.freeze([
    '/static/js/nav_primary_cta.js',
    '/static/js/home_screen_v2.js',
    '/static/js/content_screen_v2.js',
    '/static/js/calendar_screen_v2.js',
    '/static/js/analytics_screen_v2.js',
    '/static/js/accounts_screen_v2.js',
  ]);

  function mountUiV2Assets(doc) {
    const targetDoc = doc || (typeof document !== 'undefined' ? document : null);
    if (!targetDoc || !targetDoc.head || !targetDoc.body) {
      return { styles: 0, scripts: 0 };
    }
    let mountedStyles = 0;
    let mountedScripts = 0;
    UI_V2_STYLES.forEach((href) => {
      if (targetDoc.querySelector('link[href="' + href + '"]')) {
        return;
      }
      const link = targetDoc.createElement('link');
      link.rel = 'stylesheet';
      link.href = href;
      targetDoc.head.appendChild(link);
      mountedStyles += 1;
    });
    UI_V2_SCRIPTS.forEach((src) => {
      if (targetDoc.querySelector('script[src="' + src + '"]')) {
        return;
      }
      const script = targetDoc.createElement('script');
      script.src = src;
      script.defer = true;
      targetDoc.body.appendChild(script);
      mountedScripts += 1;
    });
    return { styles: mountedStyles, scripts: mountedScripts };
  }

  if (typeof window !== 'undefined') {
    window.HTStudioPayload = { normalize, fingerprint, mountUiV2Assets };
  }
  if (typeof document !== 'undefined') {
    if (document.readyState === 'loading') {
      document.addEventListener('DOMContentLoaded', () => mountUiV2Assets(document));
    } else {
      mountUiV2Assets(document);
    }
  }
})();
