/* global module */
/* HT STUDIO PR-B — Workspace compatibility and library UX controller.
 * app.js remains the only owner of workspace visibility and hash routing.
 * This module mirrors the real eight workspaces, improves library controls,
 * and enforces single-video playback. AI-program screens are intentionally absent
 * until their backend and UI are integrated.
 */
(function (root) {
  "use strict";

  const STUDIO_SECTIONS = Object.freeze([
    Object.freeze({ id: "dashboard", label: "الرئيسية", subtitle: "مؤشرات الأداء والتنبيهات" }),
    Object.freeze({ id: "studio", label: "الاستوديو", subtitle: "إنشاء المحتوى والمعاينة" }),
    Object.freeze({ id: "drafts", label: "المسودات", subtitle: "إدارة المسودات والبحث والتصفية" }),
    Object.freeze({ id: "contentLibrary", label: "مكتبة المحتوى", subtitle: "المنشورات والوسائط" }),
    Object.freeze({ id: "analytics", label: "التحليلات", subtitle: "المحتوى الذي جلب متابعين جدداً" }),
    Object.freeze({ id: "calendar", label: "الجدولة", subtitle: "التقويم والمواعيد القادمة" }),
    Object.freeze({ id: "queue", label: "العمليات والموافقات", subtitle: "طلبات الموافقة وحالة العمليات" }),
    Object.freeze({ id: "accounts", label: "الحسابات", subtitle: "الحسابات والاتصالات" }),
    Object.freeze({ id: "platformInfo", label: "عن المنصة والتواصل", subtitle: "معلومات المنصة ووسائل التواصل" }),
  ]);

  const VALID_WORKSPACES = new Set(STUDIO_SECTIONS.map((section) => section.id));
  const LEGACY_ALIASES = Object.freeze({
    home: "dashboard",
    live: "studio",
    library: "contentLibrary",
    scheduling: "calendar",
    settings: "accounts",
    about: "platformInfo",
    contact: "platformInfo",
  });

  function normalizeWorkspace(value) {
    const candidate = String(value || "").trim();
    const normalized = LEGACY_ALIASES[candidate] || candidate;
    return VALID_WORKSPACES.has(normalized) ? normalized : "dashboard";
  }

  function resolveSectionFromHash(hashValue) {
    const raw = String(hashValue || "").replace(/^#/, "").trim();
    const match = raw.match(/(?:^|&)section=([a-zA-Z0-9_-]+)/);
    return normalizeWorkspace(match ? match[1] : raw);
  }

  function buildSectionHash(sectionId) {
    return "#" + normalizeWorkspace(sectionId);
  }

  const PRIMARY_GROUPS = Object.freeze({
    dashboard: "dashboard", studio: "studio", drafts: "drafts", contentLibrary: "studio",
    analytics: "analytics", calendar: "calendar", queue: "queue", accounts: "queue"
  });

  function primaryGroup(workspaceId) {
    return PRIMARY_GROUPS[workspaceId] || workspaceId;
  }

  function syncWorkspaceLinks(doc, workspaceId) {
    if (!doc || typeof doc.querySelectorAll !== "function") return;
    doc.querySelectorAll(".primary-nav [data-workspace-link]").forEach((link) => {
      link.classList.toggle("is-current-group", link.getAttribute("data-workspace") === primaryGroup(workspaceId));
    });
    doc.querySelectorAll("[data-workspace-link]").forEach((link) => {
      if (link.getAttribute("data-workspace") === workspaceId) {
        link.setAttribute("aria-current", "page");
      } else {
        link.removeAttribute("aria-current");
      }
    });
  }

  function activateSection(sectionId, options) {
    const safeId = normalizeWorkspace(sectionId);
    const doc = options && options.document ? options.document : root.document;
    const location = options && options.location ? options.location : root.location;
    if (location && location.hash !== buildSectionHash(safeId)) {
      location.hash = buildSectionHash(safeId);
    } else {
      syncWorkspaceLinks(doc, safeId);
    }
    return safeId;
  }

  function ensureSingleVideoPlayback(rootEl) {
    if (!rootEl || typeof rootEl.addEventListener !== "function") return;
    rootEl.addEventListener(
      "play",
      function (event) {
        const current = event.target;
        if (!current || current.tagName !== "VIDEO") return;
        const videos = rootEl.querySelectorAll("video");
        videos.forEach((video) => {
          if (video !== current && !video.paused) video.pause();
        });
      },
      true
    );
  }

  function applyLibraryGridLayout(contentItems, columns) {
    if (!contentItems || typeof contentItems.querySelector !== "function") return false;
    const safeColumns = columns === "4" ? "4" : "2";
    contentItems.dataset.libraryColumns = safeColumns;
    const grid = contentItems.querySelector(".content-grid");
    if (!grid) return false;
    grid.setAttribute("data-studio-library-grid", "true");
    grid.setAttribute("data-cols", safeColumns);
    return true;
  }

  function initLibraryGridControls(doc) {
    if (!doc) return;
    const contentItems = doc.getElementById("contentItems");
    if (!contentItems) return;
    const toggles = doc.querySelectorAll("[data-library-cols]");
    const apply = () => {
      const columns = contentItems.dataset.libraryColumns || "2";
      applyLibraryGridLayout(contentItems, columns);
      toggles.forEach((button) => {
        const active = (button.getAttribute("data-library-cols") === "4" ? "4" : "2") === columns;
        button.classList.toggle("is-active", active);
        button.setAttribute("aria-pressed", active ? "true" : "false");
      });
    };

    toggles.forEach((button) => {
      button.addEventListener("click", function () {
        contentItems.dataset.libraryColumns = button.getAttribute("data-library-cols") === "4" ? "4" : "2";
        apply();
      });
    });

    if (typeof root.MutationObserver === "function") {
      const observer = new root.MutationObserver(apply);
      observer.observe(contentItems, { childList: true, subtree: true });
      contentItems.__studioLibraryGridObserver = observer;
    }
    apply();
    ensureSingleVideoPlayback(contentItems);
  }

  function mountTopbarLogout(doc, targetContainerId) {
    if (!doc) return null;
    const target = doc.getElementById(targetContainerId || "studioTopbarActions");
    const existingLogout = doc.getElementById("logoutBtn") || doc.querySelector("[data-logout-button]");
    if (!target || !existingLogout) return null;
    if (!target.contains(existingLogout)) {
      existingLogout.classList.add("studio-topbar-logout");
      target.appendChild(existingLogout);
    }
    return existingLogout;
  }

  function init() {
    const doc = root.document;
    if (!doc) return;
    initLibraryGridControls(doc);
    ensureSingleVideoPlayback(doc.getElementById("studioMediaPreview"));

    const sync = () => syncWorkspaceLinks(doc, resolveSectionFromHash(root.location ? root.location.hash : ""));
    if (typeof root.addEventListener === "function") root.addEventListener("hashchange", sync);
    sync();
  }

  const api = {
    STUDIO_SECTIONS,
    primaryGroup,
    VALID_WORKSPACES,
    resolveSectionFromHash,
    buildSectionHash,
    normalizeWorkspace,
    activateSection,
    syncWorkspaceLinks,
    mountTopbarLogout,
    ensureSingleVideoPlayback,
    applyLibraryGridLayout,
    initLibraryGridControls,
    init,
  };

  root.HTStudioNavV2 = api;
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  if (root.document && typeof root.document.addEventListener === "function") {
    if (root.document.readyState === "loading") root.document.addEventListener("DOMContentLoaded", init);
    else init();
  }
})(typeof window !== "undefined" ? window : globalThis);
