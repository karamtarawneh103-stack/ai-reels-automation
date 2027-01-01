from __future__ import annotations

import pathlib
import re
import shutil
import subprocess
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
NAV_JS = ROOT / "control_api" / "static" / "js" / "studio_nav_v2.js"
PREVIEW_JS = ROOT / "control_api" / "static" / "js" / "studio_preview_modal.js"
BRIDGE_JS = ROOT / "control_api" / "static" / "js" / "studio_preview_bridge.js"
UX_CSS = ROOT / "control_api" / "static" / "css" / "studio_ux_v2.css"
APP_JS = ROOT / "control_api" / "static" / "js" / "app.js"
DASHBOARD_HTML = ROOT / "control_api" / "dashboard.html"


class TestStudioUXV2(unittest.TestCase):
    def test_nav_maps_only_real_workspace_sections_and_legacy_aliases(self) -> None:
        source = NAV_JS.read_text(encoding="utf-8")
        ids = re.findall(r'id:\s*"([A-Za-z][A-Za-z0-9]*)"', source)
        self.assertEqual(ids, ["dashboard", "studio", "drafts", "contentLibrary", "analytics", "calendar", "queue", "accounts", "platformInfo"])
        self.assertNotIn("ai-setup", source)
        self.assertNotIn("ai-status", source)
        app_source = APP_JS.read_text(encoding="utf-8")
        self.assertIn("'platformInfo'", app_source)
        html = DASHBOARD_HTML.read_text(encoding="utf-8")
        self.assertIn('data-library-cols="2"', html)
        self.assertIn('data-library-cols="4"', html)
        self.assertIn("studio_nav_v2.js?v=5", html)
        head_html = html.split("</head>", 1)[0]
        app_css = head_html.index('<link rel="stylesheet" href="/static/css/app.css?v=46">')
        live_publish_css = head_html.index('<link rel="stylesheet" href="/static/css/live_publish.css?v=3">')
        ux_css = head_html.index('<link rel="stylesheet" href="/static/css/studio_ux_v2.css?v=5">')
        analytics_css = head_html.index('<link rel="stylesheet" href="/static/css/analytics.css?v=1">')
        self.assertLess(app_css, live_publish_css)
        self.assertLess(live_publish_css, ux_css)
        self.assertLess(ux_css, analytics_css)
        self.assertNotIn("data-studio-section", html)
        self.assertIn('id="platformInfo"', html)
        self.assertIn("workspaceAliases={about:'platformInfo',contact:'platformInfo'}", app_source)
        self.assertIn("const target=workspaceAliases[candidate]||candidate", app_source)
        self.assertLess(app_source.index("if(isAuthCallbackHash(hash))return 'dashboard'"), app_source.index("const target=workspaceAliases[candidate]||candidate"))
        dialogs_script = html.index('src="/static/js/studio_dialogs.js?v=1"')
        modal_script = html.index('src="/static/js/studio_preview_modal.js?v=2"')
        bridge_script = html.index('src="/static/js/studio_preview_bridge.js?v=2"')
        nav_script = html.index('src="/static/js/studio_nav_v2.js?v=5"')
        self.assertLess(dialogs_script, modal_script)
        self.assertLess(modal_script, bridge_script)
        self.assertLess(bridge_script, nav_script)
        self.assertIn('id="studioPreviewPopupOpen"', html)
        self.assertIn('id="studioPreviewPopupStatus" role="status" aria-live="polite"', html)
        self.assertIn("workspaceIds=new Set(['dashboard','studio','drafts','contentLibrary','analytics','calendar','queue','accounts','platformInfo'])", app_source)
    def test_shared_confirm_fails_closed_and_frontend_has_no_native_dialogs(self) -> None:
        js_dir = ROOT / "control_api" / "static" / "js"
        dialogs = (js_dir / "studio_dialogs.js").read_text(encoding="utf-8")
        self.assertIn("return new Promise(resolve=>", dialogs)
        self.assertIn('event.key==="Escape"', dialogs)
        self.assertIn("finish(false)", dialogs)
        self.assertIn('accept.addEventListener("click",()=>finish(true))', dialogs)
        for script in js_dir.glob("*.js"):
            source = script.read_text(encoding="utf-8")
            self.assertNotRegex(source, r"\b(?:alert|confirm)\s*\(")
        workflow = (js_dir / "studio_workflow.js").read_text(encoding="utf-8")
        self.assertIn("executionMode==='live'&&card.dataset.currentMode!=='live'&&!(await window.htConfirm", workflow)
        composer = (js_dir / "studio_composer.js").read_text(encoding="utf-8")
        self.assertIn("async function deleteDraftById", composer)
        self.assertIn("await window.htConfirm", composer)
        bridge = BRIDGE_JS.read_text(encoding="utf-8")
        self.assertIn("await composer.getPreviewMediaUrl()", bridge)

    def test_preview_bridge_maps_platform_fields_and_is_read_only(self) -> None:
        source = BRIDGE_JS.read_text(encoding="utf-8")
        for field in ("studioFacebookMessage", "studioFacebookLink", "studioInstagramCaption", "studioInstagramTags", "studioYoutubeTitle", "studioYoutubeDescription", "studioYoutubeTags", "studioYoutubeShort", "studioMediaItems"):
            self.assertIn(field, source)
        for platform in ("facebook_feed", "instagram_feed", "instagram_reels", "youtube_video"):
            self.assertIn(platform, source)
        for forbidden in ("fetch(", "XMLHttpRequest", "media_publish", "execute_live_publish_now", "/api/"):
            self.assertNotIn(forbidden, source)

    def test_no_threads_or_draft_import_export_added(self) -> None:
        for path in (NAV_JS, PREVIEW_JS, BRIDGE_JS, UX_CSS):
            lower = path.read_text(encoding="utf-8").lower()
            self.assertNotIn("threads", lower)
            self.assertNotIn("exportdraft", lower)
            self.assertNotIn("importdraft", lower)

    def test_preview_modal_is_read_only_and_accessible(self) -> None:
        source = PREVIEW_JS.read_text(encoding="utf-8"); self.assertIn("الكلمات المفتاحية", source); self.assertIn("safeExternalLink", source); self.assertIn("studio-pv-link", source)
        for key in ("facebook_feed", "instagram_feed", "instagram_reels", "youtube_video"):
            self.assertIn(key, source)
        # Must never invoke publish endpoints or live publish helpers.
        self.assertNotIn("/api/v1/studio/live-publish", source)
        self.assertNotIn("execute_live_publish_now", source)
        self.assertNotIn("media_publish", source)
        self.assertNotIn("fetch(", source)
        self.assertNotIn("XMLHttpRequest", source)
        # Accessibility & navigation controls
        self.assertIn('role", "dialog"', source)
        self.assertIn('aria-modal", "true"', source)
        self.assertIn("aria-selected", source)
        self.assertIn("aria-pressed", source)
        self.assertIn("trapFocus", source)
        self.assertIn('overflow = "hidden"', source)
        self.assertIn("removeEventListener", source)
        self.assertIn("Escape", source)
        self.assertIn("العودة للتحرير", source)
        self.assertIn("إغلاق", source)
        self.assertIn("phone", source)
        self.assertIn("wide", source)

    def test_css_preserves_rtl_cairo_and_responsive_library_grid(self) -> None:
        css = UX_CSS.read_text(encoding="utf-8")
        self.assertIn("direction: rtl", css)
        self.assertIn('"Cairo"', css)
        self.assertIn('data-cols="4"', css)
        self.assertIn("studio-pv-phone", css)
        self.assertIn("studio-pv-wide", css)
        self.assertIn(".studio-pv-carousel-cover", css)
        self.assertIn(".studio-pv-carousel-label", css)
        self.assertIn("studio-topbar-logout", css)
        self.assertIn(".library-grid-toggles", css)
        self.assertIn("@media (max-width: 680px)", css)

    def test_nav_supports_topbar_logout_and_single_video_playback(self) -> None:
        source = NAV_JS.read_text(encoding="utf-8")
        self.assertIn("mountTopbarLogout", source)
        self.assertIn("ensureSingleVideoPlayback", source)
        self.assertIn("video.pause()", source)

    @unittest.skipUnless(shutil.which("node"), "node runtime not available")
    def test_js_behavioral_contracts_with_node(self) -> None:
        script = f"""
const assert = require('assert');
const nav = require({str(NAV_JS)!r});
const pv = require({str(PREVIEW_JS)!r});
const bridge = require({str(BRIDGE_JS)!r});

// Navigation hash & sections behavior
assert.strictEqual(nav.STUDIO_SECTIONS.length, 9);
assert.strictEqual(nav.resolveSectionFromHash('#analytics'), 'analytics');
assert.strictEqual(nav.resolveSectionFromHash('#section=scheduling'), 'calendar');
assert.strictEqual(nav.resolveSectionFromHash('#section=unknown-section'), 'dashboard');
assert.strictEqual(nav.resolveSectionFromHash('#about'), 'platformInfo');
assert.strictEqual(nav.resolveSectionFromHash('#contact'), 'platformInfo');
assert.strictEqual(nav.buildSectionHash('library'), '#contentLibrary');
assert.strictEqual(nav.buildSectionHash('invalid'), '#dashboard');
const targetLocation = {{ hash: '#dashboard' }};
assert.strictEqual(nav.activateSection('about', {{ location: targetLocation }}), 'platformInfo');
assert.strictEqual(targetLocation.hash, '#platformInfo');
const fakeGrid = {{ attributes: {{}}, setAttribute(key, value) {{ this.attributes[key] = value; }} }};
const fakeContentItems = {{ dataset: {{}}, querySelector(selector) {{ assert.strictEqual(selector, '.content-grid'); return fakeGrid; }} }};
assert.strictEqual(nav.applyLibraryGridLayout(fakeContentItems, '4'), true);
assert.strictEqual(fakeGrid.attributes['data-studio-library-grid'], 'true');
assert.strictEqual(fakeGrid.attributes['data-cols'], '4');
assert.strictEqual(nav.applyLibraryGridLayout(fakeContentItems, '2'), true);
assert.strictEqual(fakeGrid.attributes['data-cols'], '2');

// Hashtag formatting & XSS escaping
assert.strictEqual(pv.formatHashtags(['الأردن', '#HTStudio', '']), '#الأردن #HTStudio');
assert.strictEqual(pv.formatHashtags('news, tech'), '#news #tech');
const escaped = pv.escapeText('<script>alert("x")</script>');
assert.ok(!escaped.includes('<script>'));
assert.ok(escaped.includes('&lt;script&gt;'));

// Warnings behavior across platforms
assert.ok(pv.collectWarnings('instagram_feed', {{ caption: 'hi' }}).length >= 1);
const reelsWarn = pv.collectWarnings('instagram_reels', {{ mediaUrl: 'https://cdn.example/a.jpg', mediaType: 'image' }});
assert.ok(reelsWarn.some((w) => w.includes('9:16')));
const ytWarn = pv.collectWarnings('youtube_video', {{ mediaUrl: 'https://cdn.example/v.mp4', mediaType: 'video', title: '' }});
assert.ok(ytWarn.some((w) => w.includes('العنوان')));
const overWarn = pv.collectWarnings('instagram_feed', {{ mediaUrl: 'https://cdn.example/a.jpg', caption: 'x'.repeat(2300) }});
assert.ok(overWarn.some((w) => w.includes('2200')));
assert.strictEqual(
  pv.collectWarnings('facebook_feed', {{ caption: 'محتوى تجريبي' }}).length,
  0
);

// Preview markup: image vs video vs non-https blocked, device classes
const imgHtml = pv.renderPreviewMarkup('instagram_feed', {{
  accountName: 'HT STUDIO',
  title: 'عنوان <img src=x onerror=alert(1)>',
  caption: 'نص عربي',
  hashtags: ['الأردن'],
  mediaUrl: 'https://cdn.example/photo.jpg',
  mediaType: 'image',
}}, 'phone');
assert.ok(imgHtml.includes('studio-pv-phone'));
assert.ok(imgHtml.includes('<img class="studio-pv-media"'));
assert.ok(!imgHtml.includes('<img src=x'));
assert.ok(imgHtml.includes('&lt;img src=x'));

const vidHtml = pv.renderPreviewMarkup('instagram_reels', {{
  mediaUrl: 'https://cdn.example/reel.mp4',
  mediaType: 'video',
}}, 'wide');
assert.ok(vidHtml.includes('studio-pv-wide'));
assert.ok(vidHtml.includes('<video class="studio-pv-media"'));
assert.ok(vidHtml.includes('controls'));

const badUrlHtml = pv.renderPreviewMarkup('facebook_feed', {{
  mediaUrl: 'javascript:alert(1)',
  mediaType: 'image',
}}, 'phone');
assert.ok(badUrlHtml.includes('studio-pv-empty'));
assert.ok(!badUrlHtml.includes('javascript:alert(1)'));

// Focus trap cycles forward & backward
const first = {{ focused: false, focus() {{ this.focused = true; }}, hidden: false, getAttribute() {{ return null; }} }};
const last = {{ focused: false, focus() {{ this.focused = true; }}, hidden: false, getAttribute() {{ return null; }} }};
const fakeContainer = {{
  querySelectorAll() {{ return [first, last]; }},
  contains(el) {{ return el === first || el === last; }},
}};
let prevented = false;
pv.trapFocus({{ key: 'Tab', shiftKey: false, preventDefault() {{ prevented = true; }} }}, fakeContainer, {{ activeElement: last }});
assert.ok(prevented && first.focused);

prevented = false;
first.focused = false;
last.focused = false;
pv.trapFocus({{ key: 'Tab', shiftKey: true, preventDefault() {{ prevented = true; }} }}, fakeContainer, {{ activeElement: first }});
assert.ok(prevented && last.focused);


// Preview: Carousel cover/count and YouTube Shorts metadata
const carouselHtml = pv.renderPreviewMarkup("instagram_feed", {{
  mediaUrl: "https://cdn.example/cover.jpg",
  mediaType: "carousel",
  carouselItems: 4,
  postType: "carousel",
  caption: "مجموعة صور",
}}, "phone");
assert.ok(carouselHtml.includes("studio-pv-carousel-cover"));
assert.ok(carouselHtml.includes("صورة الغلاف · 4 صور"));
assert.ok(carouselHtml.includes("نوع المنشور: carousel"));

const shortHtml = pv.renderPreviewMarkup("youtube_video", {{
  title: "Short clip",
  caption: "وصف الفيديو",
  keywords: "news, tech",
  isShort: true,
  mediaUrl: "https://cdn.example/short.mp4",
  mediaType: "video",
}}, "phone");
assert.ok(shortHtml.includes("9:16 عمودي · Shorts"));
assert.ok(shortHtml.includes("الكلمات المفتاحية: news · tech"));

// Bridge: existing form fields map independently to platform preview payloads.
const bridgeValues = {{
  studioMediaType: "carousel",
  studioMediaUrl: "https://cdn.example/cover.jpg",
  studioMediaItems: "4",
  studioMasterText: "نص مشترك",
  studioFacebookMessage: "نص فيسبوك",
  studioFacebookType: "PHOTO",
  studioFacebookLink: "https://example.com",
  studioInstagramCaption: "نص انستغرام",
  studioInstagramType: "CAROUSEL",
  studioInstagramTags: "#tag1 #tag2,tag3",
  studioYoutubeTitle: "عنوان يوتيوب",
  studioYoutubeDescription: "وصف يوتيوب",
  studioYoutubeTags: "news, tech",
}};
const bridgeDoc = {{
  querySelectorAll() {{
    return [{{ value: "facebook" }}, {{ value: "instagram" }}, {{ value: "youtube" }}];
  }},
  getElementById(id) {{
    if (id === "studioYoutubeShort") return {{ checked: true }};
    return Object.prototype.hasOwnProperty.call(bridgeValues, id)
      ? {{ value: bridgeValues[id] }}
      : null;
  }},
}};
const adapted = bridge.collectPayload(bridgeDoc);
assert.deepStrictEqual(adapted.platforms, ["facebook_feed", "instagram_feed", "youtube_video"]);
assert.strictEqual(adapted.mediaType, "carousel");
assert.strictEqual(adapted.platformData.facebook_feed.carouselItems, 4);
assert.strictEqual(adapted.platformData.facebook_feed.postType, "photo");
assert.strictEqual(adapted.platformData.instagram_feed.postType, "carousel");
assert.strictEqual(adapted.platformData.instagram_feed.carouselItems, 4);
assert.deepStrictEqual(adapted.platformData.instagram_feed.hashtags, ["tag1", "tag2", "tag3"]);
assert.strictEqual(adapted.platformData.youtube_video.isShort, true);
assert.strictEqual(adapted.platformData.youtube_video.carouselItems, 4);

const reelValues = {{ ...bridgeValues, studioMediaType: "none", studioInstagramType: "REEL" }};
const reelDoc = {{
  querySelectorAll() {{ return [{{ value: "instagram" }}]; }},
  getElementById(id) {{
    if (id === "studioYoutubeShort") return {{ checked: false }};
    return Object.prototype.hasOwnProperty.call(reelValues, id)
      ? {{ value: reelValues[id] }}
      : null;
  }},
}};
const reelPayload = bridge.collectPayload(reelDoc);
assert.deepStrictEqual(reelPayload.platforms, ["instagram_reels"]);
assert.strictEqual(reelPayload.mediaUrl, "");
assert.strictEqual(reelPayload.platformData.instagram_reels.postType, "reel");

const emptyPayload = bridge.collectPayload({{
  querySelectorAll() {{ return []; }},
  getElementById() {{ return null; }},
}});
assert.deepStrictEqual(emptyPayload.platforms, []);

// Keyboard focus is returned to the recreated active platform tab.
let platformFocusCalled = false;
const platformTab = {{ focus() {{ platformFocusCalled = true; }} }};
const fakeTabs = {{
  querySelector(selector) {{
    assert.ok(selector.includes("instagram_feed"));
    return platformTab;
  }},
}};
assert.strictEqual(pv.restorePlatformTabFocus(fakeTabs, "instagram_feed", true), true);
assert.ok(platformFocusCalled);
assert.strictEqual(pv.restorePlatformTabFocus(fakeTabs, "instagram_feed", false), false);

console.log('NODE_BEHAVIORAL_TESTS_OK');
"""
        proc = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=False)
        self.assertEqual(proc.returncode, 0, msg=f"stderr:\n{proc.stderr}\nstdout:\n{proc.stdout}")
        self.assertIn("NODE_BEHAVIORAL_TESTS_OK", proc.stdout)


if __name__ == "__main__":
    unittest.main()
