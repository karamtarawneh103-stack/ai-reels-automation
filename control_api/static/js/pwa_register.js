/* HT STUDIO PWA Service Worker Registration (Phase 1.6)
 * Registers /static/sw.js with explicit /static/ scope and surfaces failures.
 */

(function registerStudioPwa() {
  if (!("serviceWorker" in navigator)) {
    return;
  }

  window.addEventListener("load", () => {
    navigator.serviceWorker
      .register("/static/sw.js", { scope: "/static/" })
      .catch((error) => {
        console.error("HT STUDIO: فشل تسجيل Service Worker:", error);
        if (typeof window.htNotify === "function") {
          window.htNotify("تعذر تفعيل وضع التطبيق الساكن.", "warning");
        }
      });
  });
})();
