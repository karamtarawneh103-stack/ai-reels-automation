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


class TestStudioUXV2(unittest.TestCase):
    def test_nav_defines_exact_eight_approved_sections(self) -> None:
        source = NAV_JS.read_text(encoding="utf-8")
        ids = re.findall(r'id:\s*"([a-z-]+)"', source)
        self.assertEqual(
            ids,
            [
                "home",
                "live",
                "scheduling",
                "ai-setup",
                "ai-status",
                "library",
                "settings",
                "about",
            ],
        )
        for arabic_label in (
            "الرئيسية",
            "النشر الحي",
            "الجدولة",
            "إعداد برامج النشر التلقائي",
            "حالة برامج النشر التلقائي",
            "مكتبة المحتوى",
            "الحسابات والإعدادات",
            "عن المنصة والتواصل",
        ):
            self.assertIn(arabic_label, source)

    def test_preview_bridge_maps_platform_fields_and_is_read_only(self) -> None:
        source = BRIDGE_JS.read_text(encoding="utf-8")
        for field in ("studioFacebookMessage", "studioFacebookLink", "studioInstagramCaption", "studioInstagramTags", "studioYoutubeTitle", "studioYoutubeDescription", "studioYoutubeTags", "studioYoutubeShort", "studioMediaItems"):
            self.assertIn(field, source)
        for platform in ("facebook_feed", "instagram_feed", "instagram_reels", "youtube_video"):
            self.assertIn(platform, source)
        for forbidden in ("fetch(", "XMLHttpRequest", "media_publish", "execute_live_publish_now", "/api/"):
            self.assertNotIn(forbidden, source)

    def test_no_threads_or_draft_import_export_added(self) -> None:
        for path in (NAV_JS, PREVIEW_JS, UX_CSS):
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
assert.strictEqual(nav.STUDIO_SECTIONS.length, 8);
assert.strictEqual(nav.resolveSectionFromHash('#section=scheduling'), 'scheduling');
assert.strictEqual(nav.resolveSectionFromHash('#section=unknown-section'), 'home');
assert.strictEqual(nav.resolveSectionFromHash('ai-setup'), 'ai-setup');
assert.strictEqual(nav.buildSectionHash('library'), '#section=library');
assert.strictEqual(nav.buildSectionHash('invalid'), '#section=home');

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
