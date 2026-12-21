/* HT STUDIO PR-B — Read-only adapter from the existing studio form to the preview modal.
 * Reads current form values only. It never saves, uploads, approves, or publishes content.
 */
(function (root) {
  "use strict";

  function value(doc, id) {
    const node = doc.getElementById(id);
    return node && node.value != null ? String(node.value).trim() : "";
  }

  function collectPayload(doc) {
    const selected = Array.from(doc.querySelectorAll('input[name="studioPlatform"]:checked') || [])
      .map((node) => String(node.value || "").toLowerCase());
    const mediaTypeValue = value(doc, "studioMediaType").toLowerCase();
    const mediaUrl = mediaTypeValue === "none" ? "" : value(doc, "studioMediaUrl");
    const mediaType = mediaTypeValue === "video" ? "video" : (mediaTypeValue === "carousel" ? "carousel" : "image");
    const carouselItems = mediaTypeValue === "carousel"
      ? Math.max(0, Math.min(10, Number(value(doc, "studioMediaItems")) || 0))
      : 0;
    const masterText = value(doc, "studioMasterText");
    const platforms = [];
    const platformData = {};

    if (selected.includes("facebook")) {
      platforms.push("facebook_feed");
      platformData.facebook_feed = {
        accountName: "Facebook Page",
        caption: value(doc, "studioFacebookMessage") || masterText,
        mediaUrl,
        mediaType,
        carouselItems,
        postType: value(doc, "studioFacebookType").toLowerCase() || "text",
        externalLink: value(doc, "studioFacebookLink"),
      };
    }

    if (selected.includes("instagram")) {
      const postType = value(doc, "studioInstagramType").toLowerCase() || "feed";
      const key = postType === "reel" ? "instagram_reels" : "instagram_feed";
      platforms.push(key);
      platformData[key] = {
        accountName: "Instagram Professional",
        caption: value(doc, "studioInstagramCaption") || masterText,
        hashtags: value(doc, "studioInstagramTags")
          .split(/[,\s]+/).map((tag) => tag.trim().replace(/^#/, "")).filter(Boolean),
        mediaUrl,
        mediaType,
        carouselItems,
        postType,
      };
    }

    if (selected.includes("youtube")) {
      platforms.push("youtube_video");
      platformData.youtube_video = {
        accountName: "YouTube",
        title: value(doc, "studioYoutubeTitle"),
        caption: value(doc, "studioYoutubeDescription") || masterText,
        mediaUrl,
        mediaType,
        keywords: value(doc, "studioYoutubeTags"),
        isShort: !!(doc.getElementById("studioYoutubeShort") && doc.getElementById("studioYoutubeShort").checked),
        carouselItems,
      };
    }

    return { platforms, platformData, mediaUrl, mediaType };
  }

  function init() {
    const doc = root.document;
    if (!doc) return;
    const button = doc.querySelector("[data-studio-preview-open]");
    if (!button || button.dataset.previewBridgeBound) return;
    button.dataset.previewBridgeBound = "true";
    button.addEventListener("click", function () {
      const status = doc.getElementById("studioPreviewPopupStatus");
      const payload = collectPayload(doc);
      if (!payload.platforms.length) {
        if (status) status.textContent = "لم تُحدَّد منصة في النموذج. اختر منصة واحدة على الأقل لمعاينة المنشور.";
        return;
      }
      if (status) status.textContent = "";
      if (root.HTStudioPreviewModal && typeof root.HTStudioPreviewModal.open === "function") {
        root.HTStudioPreviewModal.open(payload);
      } else if (status) {
        status.textContent = "تعذر تحميل وحدة المعاينة.";
      }
    });
  }

  if (root.document) {
    if (root.document.readyState === "loading") {
      root.document.addEventListener("DOMContentLoaded", init);
    } else {
      init();
    }
  }
  if (typeof module !== "undefined" && module.exports) {
    module.exports = { collectPayload };
  }
})(typeof window !== "undefined" ? window : globalThis);
