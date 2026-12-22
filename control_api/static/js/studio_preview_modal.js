/* HT STUDIO PR-B — Standalone Platform Preview Popup Modal
 * Read-only preview: NEVER triggers publishing or modifies draft state.
 * Supports: Facebook Feed, Instagram Feed, Instagram Reels, YouTube Video.
 * Supports: Phone (390px) & Wide Screen (680px) views with live media/text warnings.
 * Accessibility: focus trap (Tab/Shift+Tab), focus restore, Escape close,
 * safe outside-click close, ARIA tab/dialog attributes, and background scroll lock.
 */
(function (root) {
  "use strict";

  const PREVIEW_PLATFORMS = Object.freeze({
    facebook_feed: Object.freeze({ key: "facebook_feed", label: "Facebook Feed", maxChars: 63206, aspectHint: "16:9 أو 1:1" }),
    instagram_feed: Object.freeze({ key: "instagram_feed", label: "Instagram Feed", maxChars: 2200, aspectHint: "4:5 أو 1:1" }),
    instagram_reels: Object.freeze({ key: "instagram_reels", label: "Instagram Reels", maxChars: 2200, aspectHint: "9:16 عمودي" }),
    youtube_video: Object.freeze({ key: "youtube_video", label: "YouTube Video", maxChars: 5000, aspectHint: "16:9 أفقي أو 9:16 Shorts" }),
  });

  const FOCUSABLE_SELECTOR = [
    "button:not([disabled])",
    "[href]",
    "input:not([disabled])",
    "select:not([disabled])",
    "textarea:not([disabled])",
    '[tabindex]:not([tabindex="-1"])',
  ].join(",");

  function collectWarnings(platformKey, data) {
    const warnings = [];
    const cfg = PREVIEW_PLATFORMS[platformKey] || PREVIEW_PLATFORMS.facebook_feed;
    const text = String((data && data.caption) || "").trim();
    const title = String((data && data.title) || "").trim();
    const mediaUrl = String((data && data.mediaUrl) || "").trim();
    const mediaType = String((data && data.mediaType) || "image").toLowerCase();

    if (!mediaUrl && (platformKey === "instagram_feed" || platformKey === "instagram_reels" || platformKey === "youtube_video")) {
      warnings.push("لا توجد وسائط مرفقة حالياً؛ تتطلب هذه المنصة صورة أو فيديو صالحاً قبل النشر.");
    }
    if (platformKey === "instagram_reels" && mediaType !== "video") {
      warnings.push("تنبيه: Instagram Reels يوصي بملف فيديو عمودي بنسبة 9:16.");
    }
    if (platformKey === "youtube_video" && !title) {
      warnings.push("العنوان مطلوب عند رفع فيديو إلى YouTube.");
    }
    if (text.length > cfg.maxChars) {
      warnings.push("طول النص (" + text.length + ") يتجاوز الحد الأقصى للمنصة (" + cfg.maxChars + ").");
    }
    return warnings;
  }

  function escapeText(value) {
    return String(value == null ? "" : value)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function formatHashtags(tags) {
    if (!tags) return "";
    const list = Array.isArray(tags) ? tags : String(tags).split(/[\s,]+/);
    return list
      .map((t) => String(t || "").trim())
      .filter(Boolean)
      .map((t) => (t.startsWith("#") ? t : "#" + t))
      .join(" ");
  }

  function renderPreviewMarkup(platformKey, data, deviceMode) {
    const cfg = PREVIEW_PLATFORMS[platformKey] || PREVIEW_PLATFORMS.facebook_feed;
    const safeMode = deviceMode === "wide" ? "wide" : "phone";
    const accountName = escapeText((data && data.accountName) || "HT STUDIO");
    const title = escapeText((data && data.title) || "");
    const caption = escapeText((data && data.caption) || "");
    const hashtags = escapeText(formatHashtags(data && data.hashtags));
    const keywords = platformKey === "youtube_video" && data && data.keywords
      ? escapeText(String(data.keywords).split(/[,\s]+/).map((tag) => tag.trim()).filter(Boolean).join(" · "))
      : "";
    const externalLink = String((data && data.externalLink) || "").trim();
    const safeExternalLink = /^https?:\/\//i.test(externalLink) ? escapeText(externalLink) : "";
    const carouselItems = Math.max(0, Math.min(10, Number(data && data.carouselItems) || 0));
    const isShort = platformKey === "youtube_video" && !!(data && data.isShort);
    const postType = String((data && data.postType) || "").trim().toLowerCase();
    const postTypeText = postType ? escapeText(postType) : "";
    const aspectHint = isShort ? "9:16 عمودي · Shorts" : cfg.aspectHint;
    const mediaUrl = String((data && data.mediaUrl) || "").trim();
    const mediaType = String((data && data.mediaType) || "image").toLowerCase();
    const warnings = collectWarnings(cfg.key, data);

    let mediaHtml = '<div class="studio-pv-empty">لا توجد وسائط مرفقة — معاينة نصية فقط</div>';
    if (mediaUrl && /^https?:\/\//i.test(mediaUrl)) {
      const safeUrl = escapeText(mediaUrl);
      if (mediaType === "video") {
        mediaHtml =
          '<video class="studio-pv-media" src="' + safeUrl + '" controls preload="metadata" playsinline></video>';
      } else if (mediaType === "carousel") {
        const carouselLabel = carouselItems >= 2
          ? "صورة الغلاف · " + carouselItems + " صور"
          : "صورة الغلاف · عدد الصور غير محدد";
        mediaHtml =
          '<div class="studio-pv-carousel-cover"><img class="studio-pv-media" src="' + safeUrl + '" alt="' + (title || "صورة غلاف مجموعة الصور") + '" loading="lazy"><span class="studio-pv-carousel-label">' + escapeText(carouselLabel) + "</span></div>";
      } else {
        mediaHtml =
          '<img class="studio-pv-media" src="' + safeUrl + '" alt="' + (title || "معاينة الوسائط") + '" loading="lazy">';
      }
    }

    const warningsHtml = warnings.length
      ? '<ul class="studio-pv-warnings" role="alert">' +
        warnings.map((w) => "<li>" + escapeText(w) + "</li>").join("") +
        "</ul>"
      : "";

    return (
      '<article class="studio-pv-card studio-pv-' + safeMode + ' studio-pv-platform-' + cfg.key + '">' +
      '<header class="studio-pv-head">' +
      '<strong class="studio-pv-account">' + accountName + "</strong>" +
      '<span class="studio-pv-badge">' + escapeText(cfg.label) + " · " + escapeText(aspectHint) + "</span>" +
      "</header>" +
      '<div class="studio-pv-media-wrap">' + mediaHtml + "</div>" +
      '<div class="studio-pv-body">' +
      (title ? '<h4 class="studio-pv-title">' + title + "</h4>" : "") +
      (caption ? '<p class="studio-pv-caption">' + caption + "</p>" : "") +
      (hashtags ? '<p class="studio-pv-tags">' + hashtags + "</p>" : "") +
      (safeExternalLink ? '<p class="studio-pv-link">رابط خارجي: ' + safeExternalLink + "</p>" : "") +
      (keywords ? '<p class="studio-pv-tags">الكلمات المفتاحية: ' + keywords + "</p>" : "") +
      (postTypeText ? '<p class="studio-pv-tags">نوع المنشور: ' + postTypeText + "</p>" : "") +
      "</div>" +
      warningsHtml +
      "</article>"
    );
  }

  function getFocusableElements(container) {
    if (!container || typeof container.querySelectorAll !== "function") return [];
    return Array.prototype.slice.call(container.querySelectorAll(FOCUSABLE_SELECTOR)).filter(function (el) {
      return !el.hidden && el.getAttribute("aria-hidden") !== "true";
    });
  }

  function trapFocus(event, container, doc) {
    if (!event || event.key !== "Tab" || !container) return;
    const focusables = getFocusableElements(container);
    if (!focusables.length) return;
    const first = focusables[0];
    const last = focusables[focusables.length - 1];
    const active = doc && doc.activeElement;
    if (event.shiftKey) {
      if (active === first || !container.contains(active)) {
        event.preventDefault();
        if (typeof last.focus === "function") last.focus();
      }
    } else if (active === last || !container.contains(active)) {
      event.preventDefault();
      if (typeof first.focus === "function") first.focus();
    }
  }

  function closeModal(modalEl, lastFocused, doc) {
    if (!modalEl) return;
    const ownerDoc = doc || root.document;

    if (modalEl._pvKeyDownHandler && ownerDoc && typeof ownerDoc.removeEventListener === "function") {
      ownerDoc.removeEventListener("keydown", modalEl._pvKeyDownHandler);
      modalEl._pvKeyDownHandler = null;
    }

    if (ownerDoc && ownerDoc.body && modalEl._pvPrevOverflow !== undefined) {
      ownerDoc.body.style.overflow = modalEl._pvPrevOverflow;
      modalEl._pvPrevOverflow = undefined;
    }

    modalEl.hidden = true;
    modalEl.setAttribute("aria-hidden", "true");
    if (typeof modalEl.querySelectorAll === "function") {
      modalEl.querySelectorAll("video").forEach((v) => {
        if (!v.paused && typeof v.pause === "function") v.pause();
      });
    }
    if (lastFocused && typeof lastFocused.focus === "function") {
      lastFocused.focus();
    }
  }

  function restorePlatformTabFocus(tabsEl, platformKey, shouldRestore) {
    if (!shouldRestore || !tabsEl || typeof tabsEl.querySelector !== "function") return false;
    const activeTab = tabsEl.querySelector('[data-pv-platform="' + platformKey + '"]');
    if (!activeTab || typeof activeTab.focus !== "function") return false;
    activeTab.focus();
    return true;
  }

  function open(payload) {
    const doc = root.document;
    if (!doc) return null;

    let modal = doc.getElementById("studioPreviewPopup");
    if (!modal) {
      modal = doc.createElement("div");
      modal.id = "studioPreviewPopup";
      modal.className = "studio-pv-overlay";
      modal.setAttribute("role", "dialog");
      modal.setAttribute("aria-modal", "true");
      modal.setAttribute("aria-labelledby", "studioPreviewPopupTitle");
      modal.innerHTML =
        '<div class="studio-pv-dialog" dir="rtl">' +
        '<header class="studio-pv-dialog-head">' +
        '<h3 id="studioPreviewPopupTitle">معاينة المنشور (للقراءة فقط — لا ينشر)</h3>' +
        '<button type="button" class="studio-pv-close" data-pv-close dir="ltr" aria-label="إغلاق المعاينة"><span aria-hidden="true">×</span></button>' +
        "</header>" +
        '<div class="studio-pv-toolbar">' +
        '<div class="studio-pv-tabs" data-pv-tabs role="tablist" aria-label="منصات المعاينة"></div>' +
        '<div class="studio-pv-devices" role="group" aria-label="حجم شاشة المعاينة">' +
        '<button type="button" data-pv-device="phone" class="is-active" aria-pressed="true">هاتف</button>' +
        '<button type="button" data-pv-device="wide" aria-pressed="false">شاشة أوسع</button>' +
        "</div>" +
        "</div>" +
        '<div class="studio-pv-stage" data-pv-stage role="tabpanel" id="studioPreviewStage"></div>' +
        '<footer class="studio-pv-dialog-foot">' +
        '<button type="button" class="studio-pv-back" data-pv-close>العودة للتحرير</button>' +
        '<button type="button" class="studio-pv-close-btn" data-pv-close>إغلاق</button>' +
        "</footer>" +
        "</div>";
      doc.body.appendChild(modal);
    }

    // Clean up any previous open session listeners before binding fresh ones.
    if (modal._pvKeyDownHandler && typeof doc.removeEventListener === "function") {
      doc.removeEventListener("keydown", modal._pvKeyDownHandler);
      modal._pvKeyDownHandler = null;
    }

    const lastFocused = doc.activeElement;
    if (doc.body && modal._pvPrevOverflow === undefined) {
      modal._pvPrevOverflow = doc.body.style.overflow || "";
      doc.body.style.overflow = "hidden";
    }

    const platforms =
      Array.isArray(payload && payload.platforms) && payload.platforms.length
        ? payload.platforms.filter((k) => PREVIEW_PLATFORMS[k])
        : ["facebook_feed", "instagram_feed", "instagram_reels", "youtube_video"];

    let activePlatform = platforms[0] || "facebook_feed";
    let activeDevice = "phone";

    const tabsEl = modal.querySelector("[data-pv-tabs]");
    const stageEl = modal.querySelector("[data-pv-stage]");

    function paint(options) {
      const restoreTabFocus = !!(options && options.restorePlatformFocus);
      if (tabsEl) {
        tabsEl.innerHTML = platforms
          .map((key) => {
            const selected = key === activePlatform;
            return (
              '<button type="button" role="tab" data-pv-platform="' + key +
              '" aria-selected="' + (selected ? "true" : "false") +
              '" aria-controls="studioPreviewStage" tabindex="' + (selected ? "0" : "-1") +
              '" class="' + (selected ? "is-active" : "") + '">' +
              escapeText(PREVIEW_PLATFORMS[key].label) + "</button>"
            );
          })
          .join("");
        restorePlatformTabFocus(tabsEl, activePlatform, restoreTabFocus);
      }
      if (stageEl) {
        stageEl.innerHTML = renderPreviewMarkup(activePlatform, Object.assign({}, payload || {}, (payload && payload.platformData && payload.platformData[activePlatform]) || {}), activeDevice);
      }
      modal.querySelectorAll("[data-pv-device]").forEach((btn) => {
        const isCurrent = btn.getAttribute("data-pv-device") === activeDevice;
        btn.classList.toggle("is-active", isCurrent);
        btn.setAttribute("aria-pressed", isCurrent ? "true" : "false");
      });
    }

    modal.onclick = function (event) {
      const target = event.target;
      if (!target) return;
      if (target === modal || (typeof target.closest === "function" && target.closest("[data-pv-close]"))) {
        closeModal(modal, lastFocused, doc);
        return;
      }
      const pBtn = typeof target.closest === "function" ? target.closest("[data-pv-platform]") : null;
      if (pBtn) {
        activePlatform = pBtn.getAttribute("data-pv-platform") || activePlatform;
        paint({ restorePlatformFocus: true });
        return;
      }
      const dBtn = typeof target.closest === "function" ? target.closest("[data-pv-device]") : null;
      if (dBtn) {
        activeDevice = dBtn.getAttribute("data-pv-device") === "wide" ? "wide" : "phone";
        paint();
      }
    };

    const onKeyDown = function (event) {
      if (event.key === "Escape") {
        event.preventDefault();
        closeModal(modal, lastFocused, doc);
        return;
      }
      if (event.key === "Tab") {
        trapFocus(event, modal, doc);
      }
    };
    modal._pvKeyDownHandler = onKeyDown;
    doc.addEventListener("keydown", onKeyDown);

    paint();
    modal.hidden = false;
    modal.setAttribute("aria-hidden", "false");

    const closeBtn = modal.querySelector(".studio-pv-close");
    if (closeBtn && typeof closeBtn.focus === "function") {
      closeBtn.focus();
    }
    return modal;
  }

  const api = {
    PREVIEW_PLATFORMS,
    collectWarnings,
    formatHashtags,
    escapeText,
    renderPreviewMarkup,
    restorePlatformTabFocus,
    trapFocus,
    open,
    close: closeModal,
  };

  root.HTStudioPreviewModal = api;
  if (typeof module !== "undefined" && module.exports) {
    module.exports = api;
  }
})(typeof window !== "undefined" ? window : globalThis);
