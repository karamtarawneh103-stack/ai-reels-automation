/* HT STUDIO PR-B — Standalone Platform Preview Popup Modal
 * Read-only preview: NEVER triggers publishing or modifies draft state.
 * Supports: Facebook Feed, Instagram Feed, Instagram Reels, YouTube Video.
 * Supports: Phone (390px) & Wide Screen (680px) views with live media/text warnings.
 */
(function (root) {
  "use strict";

  const PREVIEW_PLATFORMS = Object.freeze({
    facebook_feed: Object.freeze({ key: "facebook_feed", label: "Facebook Feed", maxChars: 63206, aspectHint: "16:9 أو 1:1" }),
    instagram_feed: Object.freeze({ key: "instagram_feed", label: "Instagram Feed", maxChars: 2200, aspectHint: "4:5 أو 1:1" }),
    instagram_reels: Object.freeze({ key: "instagram_reels", label: "Instagram Reels", maxChars: 2200, aspectHint: "9:16 عمودي" }),
    youtube_video: Object.freeze({ key: "youtube_video", label: "YouTube Video", maxChars: 5000, aspectHint: "16:9 أفقي أو 9:16 Shorts" }),
  });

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
    const mediaUrl = String((data && data.mediaUrl) || "").trim();
    const mediaType = String((data && data.mediaType) || "image").toLowerCase();
    const warnings = collectWarnings(cfg.key, data);

    let mediaHtml = '<div class="studio-pv-empty">لا توجد وسائط مرفقة — معاينة نصية فقط</div>';
    if (mediaUrl && /^https?:\/\//i.test(mediaUrl)) {
      const safeUrl = escapeText(mediaUrl);
      if (mediaType === "video") {
        mediaHtml =
          '<video class="studio-pv-media" src="' + safeUrl + '" controls preload="metadata" playsinline></video>';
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
      '<span class="studio-pv-badge">' + escapeText(cfg.label) + " · " + escapeText(cfg.aspectHint) + "</span>" +
      "</header>" +
      '<div class="studio-pv-media-wrap">' + mediaHtml + "</div>" +
      '<div class="studio-pv-body">' +
      (title ? '<h4 class="studio-pv-title">' + title + "</h4>" : "") +
      (caption ? '<p class="studio-pv-caption">' + caption + "</p>" : "") +
      (hashtags ? '<p class="studio-pv-tags">' + hashtags + "</p>" : "") +
      "</div>" +
      warningsHtml +
      "</article>"
    );
  }

  function closeModal(modalEl, lastFocused) {
    if (!modalEl) return;
    modalEl.hidden = true;
    modalEl.setAttribute("aria-hidden", "true");
    modalEl.querySelectorAll("video").forEach((v) => {
      if (!v.paused) v.pause();
    });
    if (lastFocused && typeof lastFocused.focus === "function") {
      lastFocused.focus();
    }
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
        '<div class="studio-pv-dialog">' +
        '<header class="studio-pv-dialog-head">' +
        '<h3 id="studioPreviewPopupTitle">معاينة المنشور (للقراءة فقط — لا ينشر)</h3>' +
        '<button type="button" class="studio-pv-close" data-pv-close aria-label="إغلاق">×</button>' +
        "</header>" +
        '<div class="studio-pv-toolbar">' +
        '<div class="studio-pv-tabs" data-pv-tabs role="tablist"></div>' +
        '<div class="studio-pv-devices">' +
        '<button type="button" data-pv-device="phone" class="is-active">هاتف</button>' +
        '<button type="button" data-pv-device="wide">شاشة أوسع</button>' +
        "</div>" +
        "</div>" +
        '<div class="studio-pv-stage" data-pv-stage></div>' +
        '<footer class="studio-pv-dialog-foot">' +
        '<button type="button" class="studio-pv-back" data-pv-close>العودة للتحرير</button>' +
        '<button type="button" class="studio-pv-close-btn" data-pv-close>إغلاق</button>' +
        "</footer>" +
        "</div>";
      doc.body.appendChild(modal);
    }

    const lastFocused = doc.activeElement;
    const platforms =
      Array.isArray(payload && payload.platforms) && payload.platforms.length
        ? payload.platforms.filter((k) => PREVIEW_PLATFORMS[k])
        : ["facebook_feed", "instagram_feed", "instagram_reels", "youtube_video"];

    let activePlatform = platforms[0] || "facebook_feed";
    let activeDevice = "phone";

    const tabsEl = modal.querySelector("[data-pv-tabs]");
    const stageEl = modal.querySelector("[data-pv-stage]");

    function paint() {
      if (tabsEl) {
        tabsEl.innerHTML = platforms
          .map(
            (key) =>
              '<button type="button" role="tab" data-pv-platform="' + key + '" class="' +
              (key === activePlatform ? "is-active" : "") + '">' +
              escapeText(PREVIEW_PLATFORMS[key].label) + "</button>"
          )
          .join("");
      }
      if (stageEl) {
        stageEl.innerHTML = renderPreviewMarkup(activePlatform, payload || {}, activeDevice);
      }
      modal.querySelectorAll("[data-pv-device]").forEach((btn) => {
        btn.classList.toggle("is-active", btn.getAttribute("data-pv-device") === activeDevice);
      });
    }

    modal.onclick = function (event) {
      const target = event.target;
      if (!target) return;
      if (target === modal || target.closest("[data-pv-close]")) {
        closeModal(modal, lastFocused);
        return;
      }
      const pBtn = target.closest("[data-pv-platform]");
      if (pBtn) {
        activePlatform = pBtn.getAttribute("data-pv-platform") || activePlatform;
        paint();
        return;
      }
      const dBtn = target.closest("[data-pv-device]");
      if (dBtn) {
        activeDevice = dBtn.getAttribute("data-pv-device") === "wide" ? "wide" : "phone";
        paint();
      }
    };

    const onKeyDown = function (event) {
      if (event.key === "Escape") {
        closeModal(modal, lastFocused);
        doc.removeEventListener("keydown", onKeyDown);
      }
    };
    doc.addEventListener("keydown", onKeyDown);

    paint();
    modal.hidden = false;
    modal.setAttribute("aria-hidden", "false");
    return modal;
  }

  const api = {
    PREVIEW_PLATFORMS,
    collectWarnings,
    formatHashtags,
    renderPreviewMarkup,
    open,
  };

  root.HTStudioPreviewModal = api;
  if (typeof module !== "undefined" && module.exports) {
    module.exports = api;
  }
})(typeof window !== "undefined" ? window : globalThis);
