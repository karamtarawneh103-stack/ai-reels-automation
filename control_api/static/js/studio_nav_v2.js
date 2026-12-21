/* HT STUDIO PR-B — 8-Section RTL Navigation & Topbar Logout Controller
 * Additive module: does NOT modify OAuth, publishing, approval, or draft storage flows.
 * Supported platforms: Facebook, Instagram, and YouTube only.
 */
(function (root) {
  "use strict";

  const STUDIO_SECTIONS = Object.freeze([
    Object.freeze({ id: "home", label: "الرئيسية", subtitle: "مؤشرات الأداء والتنبيهات" }),
    Object.freeze({ id: "live", label: "النشر الحي", subtitle: "إنشاء المنشورات ونشرها" }),
    Object.freeze({ id: "scheduling", label: "الجدولة", subtitle: "التقويم والمواعيد القادمة" }),
    Object.freeze({ id: "ai-setup", label: "إعداد برامج النشر التلقائي", subtitle: "إنشاء البرامج وتحديد مصادر المحتوى" }),
    Object.freeze({ id: "ai-status", label: "حالة برامج النشر التلقائي", subtitle: "التشغيل والإيقاف وسجل الحالة" }),
    Object.freeze({ id: "library", label: "مكتبة المحتوى", subtitle: "المنشورات والمسودات والوسائط" }),
    Object.freeze({ id: "settings", label: "الحسابات والإعدادات", subtitle: "الاتصالات والصلاحيات" }),
    Object.freeze({ id: "about", label: "عن المنصة والتواصل", subtitle: "معلومات المنصة ووسائل التواصل" }),
  ]);

  const VALID_SECTION_IDS = new Set(STUDIO_SECTIONS.map((s) => s.id));

  function resolveSectionFromHash(hashValue) {
    const raw = String(hashValue || "").replace(/^#/, "").trim();
    const match = raw.match(/section=([a-z0-9-]+)/i);
    const candidate = (match ? match[1] : raw).toLowerCase();
    return VALID_SECTION_IDS.has(candidate) ? candidate : "home";
  }

  function buildSectionHash(sectionId) {
    const safeId = VALID_SECTION_IDS.has(sectionId) ? sectionId : "home";
    return "#section=" + safeId;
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
          if (video !== current && !video.paused) {
            video.pause();
          }
        });
      },
      true
    );
  }

  function activateSection(sectionId, options) {
    const safeId = VALID_SECTION_IDS.has(sectionId) ? sectionId : "home";
    const doc = options && options.document ? options.document : root.document;
    if (!doc) return safeId;

    const sectionPanels = doc.querySelectorAll("[data-studio-section]");
    sectionPanels.forEach((panel) => {
      const matches = panel.getAttribute("data-studio-section") === safeId;
      panel.hidden = !matches;
      panel.setAttribute("aria-hidden", matches ? "false" : "true");
    });

    const navButtons = doc.querySelectorAll("[data-studio-nav-target]");
    navButtons.forEach((btn) => {
      const matches = btn.getAttribute("data-studio-nav-target") === safeId;
      btn.classList.toggle("is-active", matches);
      btn.setAttribute("aria-current", matches ? "page" : "false");
    });

    const activeMeta = STUDIO_SECTIONS.find((s) => s.id === safeId);
    const headingEl = doc.getElementById("studioActiveSectionTitle");
    if (headingEl && activeMeta) headingEl.textContent = activeMeta.label;
    const subEl = doc.getElementById("studioActiveSectionSubtitle");
    if (subEl && activeMeta) subEl.textContent = activeMeta.subtitle;

    if (root.history && typeof root.history.replaceState === "function") {
      root.history.replaceState(null, "", buildSectionHash(safeId));
    }
    return safeId;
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

  function initLibraryGridControls(doc) {
    if (!doc) return;
    const grid = doc.querySelector("[data-studio-library-grid]");
    if (!grid) return;
    const toggles = doc.querySelectorAll("[data-library-cols]");
    toggles.forEach((btn) => {
      btn.addEventListener("click", function () {
        const cols = btn.getAttribute("data-library-cols") === "4" ? "4" : "2";
        grid.setAttribute("data-cols", cols);
        toggles.forEach((item) => item.classList.toggle("is-active", item === btn));
      });
    });
    ensureSingleVideoPlayback(grid);
  }

  function init() {
    const doc = root.document;
    if (!doc) return;
    mountTopbarLogout(doc, "studioTopbarActions");
    initLibraryGridControls(doc);

    doc.addEventListener("click", function (event) {
      const btn = event.target && event.target.closest ? event.target.closest("[data-studio-nav-target]") : null;
      if (!btn) return;
      const targetId = btn.getAttribute("data-studio-nav-target");
      if (!VALID_SECTION_IDS.has(targetId)) return;
      event.preventDefault();
      activateSection(targetId, { document: doc });
      const sidebar = doc.getElementById("studioSidebar");
      if (sidebar) sidebar.classList.remove("is-open");
    });

    const initialSection = resolveSectionFromHash(root.location ? root.location.hash : "");
    if (doc.querySelector("[data-studio-section]")) {
      activateSection(initialSection, { document: doc });
    }
  }

  const api = {
    STUDIO_SECTIONS,
    resolveSectionFromHash,
    buildSectionHash,
    activateSection,
    mountTopbarLogout,
    ensureSingleVideoPlayback,
    init,
  };

  root.HTStudioNavV2 = api;
  if (typeof module !== "undefined" && module.exports) {
    module.exports = api;
  }
  if (root.document && typeof root.document.addEventListener === "function") {
    if (root.document.readyState === "loading") {
      root.document.addEventListener("DOMContentLoaded", init);
    } else {
      init();
    }
  }
})(typeof window !== "undefined" ? window : globalThis);
