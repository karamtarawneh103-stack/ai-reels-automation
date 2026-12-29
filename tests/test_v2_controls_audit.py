from __future__ import annotations

import json
import pathlib
import subprocess
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
JS_DIR = ROOT / "control_api" / "static" / "js"
CSS_DIR = ROOT / "control_api" / "static" / "css"


def _run_node(script: str) -> dict:
    proc = subprocess.run(
        ["node", "-e", script],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(proc.stdout)


class TestV2ControlsAudit(unittest.TestCase):
    def test_nav_primary_cta_rewrites_real_routes_and_fab_navigates_and_focuses(self) -> None:
        script = f"""
        const api = require({json.dumps(str(JS_DIR / "nav_primary_cta.js"))});
        function makeEl(tag, attrs = {{}}) {{
          const listeners = {{}};
          const classes = new Set();
          const children = [];
          const el = {{
            tag,
            attrs: {{ ...attrs }},
            children,
            textContent: '',
            href: attrs.href || '',
            id: attrs.id || '',
            className: '',
            focused: false,
            getAttribute(k) {{ return Object.prototype.hasOwnProperty.call(this.attrs, k) ? this.attrs[k] : null; }},
            setAttribute(k, v) {{ this.attrs[k] = String(v); if (k === 'href') this.href = String(v); }},
            appendChild(child) {{ children.push(child); return child; }},
            querySelector(sel) {{ return sel === 'span' ? children.find((c) => c.tag === 'span') || null : null; }},
            addEventListener(evt, fn) {{ listeners[evt] = fn; }},
            click() {{ if (listeners.click) listeners.click(); }},
            focus() {{ this.focused = true; }},
            classList: {{
              toggle(name, force) {{
                if (force) classes.add(name); else classes.delete(name);
              }},
              contains(name) {{ return classes.has(name); }},
            }},
          }};
          return el;
        }}
        const navLinks = ['dashboard', 'studio', 'analytics', 'calendar', 'queue'].map((ws) => {{
          const link = makeEl('a', {{ 'data-workspace': ws, href: '#' + ws }});
          const icon = makeEl('span');
          icon.textContent = '*';
          link.appendChild(icon);
          return link;
        }});
        const shell = makeEl('div');
        const composer = makeEl('textarea', {{ id: 'studioMasterText' }});
        let fabEl = null;
        const doc = {{
          querySelector(sel) {{
            if (sel === '.app-shell') return shell;
            const m = sel.match(/\\[data-workspace="([^"]+)"\\]/);
            if (m) return navLinks.find((l) => l.getAttribute('data-workspace') === m[1]) || null;
            return null;
          }},
          getElementById(id) {{
            if (id === 'newPostFab') return fabEl;
            if (id === 'studioMasterText') return composer;
            return null;
          }},
          createElement(tag) {{
            const el = makeEl(tag);
            const origSet = el;
            return origSet;
          }},
          createTextNode(text) {{ return {{ tag: '#text', textContent: text }}; }},
        }};
        const win = {{ location: {{ hash: '#queue' }}, listeners: {{}}, addEventListener(e, fn) {{ this.listeners[e] = fn; }} }};
        api.apply(doc, win);
        fabEl = shell.children.find((c) => c.id === 'newPostFab');
        const queueGroupActive = navLinks[4].classList.contains('is-current-group');
        fabEl.click();
        process.stdout.write(JSON.stringify({{
          navHrefs: navLinks.map((l) => l.getAttribute('href')),
          navWorkspaces: navLinks.map((l) => l.getAttribute('data-workspace')),
          queueGroupActive,
          fabHref: fabEl.href,
          hashAfterFabClick: win.location.hash,
          composerFocused: composer.focused,
        }}));
        """
        data = _run_node(script)
        self.assertEqual(data["navHrefs"], ["#dashboard", "#studio", "#analytics", "#calendar", "#accounts"])
        self.assertEqual(data["navWorkspaces"], ["dashboard", "studio", "analytics", "calendar", "accounts"])
        self.assertTrue(data["queueGroupActive"])
        self.assertEqual(data["fabHref"], "#studio")
        self.assertEqual(data["hashAfterFabClick"], "#studio")
        self.assertTrue(data["composerFocused"])

    def test_home_screen_v2_quick_actions_and_reactive_connection_badge(self) -> None:
        script = f"""
        const api = require({json.dumps(str(JS_DIR / "home_screen_v2.js"))});
        function makeEl(tag, id = '') {{
          const attrs = {{}};
          const children = [];
          return {{
            tag,
            id,
            attrs,
            children,
            href: '',
            textContent: '',
            className: '',
            getAttribute(k) {{ return Object.prototype.hasOwnProperty.call(attrs, k) ? attrs[k] : null; }},
            setAttribute(k, v) {{ attrs[k] = String(v); }},
            appendChild(c) {{ children.push(c); return c; }},
          }};
        }}
        const dashboard = makeEl('section', 'dashboard');
        const heading = makeEl('div');
        const statuses = {{
          homeYoutubeStatus: makeEl('strong', 'homeYoutubeStatus'),
          homeFacebookStatus: makeEl('strong', 'homeFacebookStatus'),
          homeInstagramStatus: makeEl('strong', 'homeInstagramStatus'),
        }};
        statuses.homeYoutubeStatus.setAttribute('data-state', 'loading');
        statuses.homeFacebookStatus.setAttribute('data-state', 'loading');
        statuses.homeInstagramStatus.setAttribute('data-state', 'loading');

        let observerCallback = null;
        const observedTargets = [];
        class FakeObserver {{
          constructor(cb) {{ observerCallback = cb; }}
          observe(target, opts) {{ observedTargets.push({{ id: target.id, filter: opts.attributeFilter }}); }}
        }}

        const byId = {{ dashboard, ...statuses }};
        const doc = {{
          getElementById(id) {{ return byId[id] || null; }},
          querySelector(sel) {{
            if (sel === '#dashboard .home-accounts-heading') return heading;
            return null;
          }},
          createElement(tag) {{
            const el = makeEl(tag);
            const origAppend = heading.appendChild.bind(heading);
            return el;
          }},
        }};
        const bar = api.mountQuickActions(doc);
        byId[bar.id] = bar;
        const badge = api.mountConnectionSummary(doc);
        byId[badge.id] = badge;
        const initialText = badge.textContent;
        const initialTone = badge.getAttribute('data-tone');

        api.observeConnectionStates(doc, badge, FakeObserver);
        statuses.homeYoutubeStatus.setAttribute('data-state', 'verified');
        statuses.homeFacebookStatus.setAttribute('data-state', 'verified');
        statuses.homeInstagramStatus.setAttribute('data-state', 'disconnected');
        observerCallback();
        const partialText = badge.textContent;
        const partialTone = badge.getAttribute('data-tone');

        statuses.homeInstagramStatus.setAttribute('data-state', 'verified');
        observerCallback();
        const fullText = badge.textContent;
        const fullTone = badge.getAttribute('data-tone');

        process.stdout.write(JSON.stringify({{
          actionHrefs: bar.children.map((c) => c.href),
          initialText,
          initialTone,
          partialText,
          partialTone,
          fullText,
          fullTone,
          observedIds: observedTargets.map((t) => t.id),
        }}));
        """
        data = _run_node(script)
        self.assertEqual(data["actionHrefs"], ["#studio", "#calendar", "#analytics"])
        self.assertEqual(data["initialTone"], "info")
        self.assertEqual(data["partialText"], "2 من 3 منصات متصلة")
        self.assertEqual(data["partialTone"], "warning")
        self.assertEqual(data["fullText"], "3 من 3 منصات متصلة")
        self.assertEqual(data["fullTone"], "success")
        self.assertEqual(
            data["observedIds"],
            ["homeYoutubeStatus", "homeFacebookStatus", "homeInstagramStatus"],
        )

    def test_content_screen_v2_tabs_and_live_char_meters(self) -> None:
        script = f"""
        const api = require({json.dumps(str(JS_DIR / "content_screen_v2.js"))});
        function makeEl(tag, id = '') {{
          const attrs = {{}};
          const children = [];
          const listeners = {{}};
          return {{
            tag,
            id,
            attrs,
            children,
            href: '',
            value: '',
            textContent: '',
            className: '',
            parentNode: null,
            getAttribute(k) {{ return Object.prototype.hasOwnProperty.call(attrs, k) ? attrs[k] : null; }},
            setAttribute(k, v) {{ attrs[k] = String(v); }},
            appendChild(c) {{ c.parentNode = this; children.push(c); return c; }},
            prepend(c) {{ c.parentNode = this; children.unshift(c); return c; }},
            addEventListener(evt, fn) {{ listeners[evt] = fn; }},
            emitInput(val) {{ this.value = val; if (listeners.input) listeners.input(); }},
          }};
        }}
        const studio = makeEl('section', 'studio');
        const contentLibrary = makeEl('section', 'contentLibrary');
        const igWrap = makeEl('div');
        const ytWrap = makeEl('div');
        const igField = makeEl('textarea', 'studioInstagramCaption');
        const ytField = makeEl('input', 'studioYoutubeTitle');
        igWrap.appendChild(igField);
        ytWrap.appendChild(ytField);

        const byId = {{
          studio,
          contentLibrary,
          studioInstagramCaption: igField,
          studioYoutubeTitle: ytField,
        }};
        const doc = {{
          getElementById(id) {{ return byId[id] || null; }},
          createElement(tag) {{
            const el = makeEl(tag);
            return new Proxy(el, {{
              set(target, prop, val) {{
                target[prop] = val;
                if (prop === 'id' && val) byId[val] = target;
                return true;
              }},
            }});
          }},
        }};

        api.apply(doc);
        ytField.emitInput('a'.repeat(90));
        const ytWarn = {{
          text: byId.studioYoutubeTitle_meter.textContent,
          tone: byId.studioYoutubeTitle_meter.getAttribute('data-tone'),
        }};
        ytField.emitInput('a'.repeat(105));
        const ytErr = {{
          text: byId.studioYoutubeTitle_meter.textContent,
          tone: byId.studioYoutubeTitle_meter.getAttribute('data-tone'),
        }};
        igField.emitInput('hello');
        const igInfo = {{
          text: byId.studioInstagramCaption_meter.textContent,
          tone: byId.studioInstagramCaption_meter.getAttribute('data-tone'),
        }};
        process.stdout.write(JSON.stringify({{
          studioTabHrefs: byId.contentTabs_studio.children.map((c) => c.href),
          studioActiveHref: byId.contentTabs_studio.children.find((c) => c.getAttribute('aria-current') === 'page').href,
          libraryActiveHref: byId.contentTabs_contentLibrary.children.find((c) => c.getAttribute('aria-current') === 'page').href,
          ytWarn,
          ytErr,
          igInfo,
        }}));
        """
        data = _run_node(script)
        self.assertEqual(data["studioTabHrefs"], ["#studio", "#contentLibrary"])
        self.assertEqual(data["studioActiveHref"], "#studio")
        self.assertEqual(data["libraryActiveHref"], "#contentLibrary")
        self.assertEqual(data["ytWarn"], {"text": "90 / 100 حرف", "tone": "warning"})
        self.assertEqual(data["ytErr"], {"text": "105 / 100 حرف", "tone": "error"})
        self.assertEqual(data["igInfo"], {"text": "5 / 2200 حرف", "tone": "info"})

    def test_accounts_screen_v2_removes_cosmetic_tabs_and_keeps_reactive_badge(self) -> None:
        script = f"""
        const api = require({json.dumps(str(JS_DIR / "accounts_screen_v2.js"))});
        function makeEl(tag, id = '') {{
          const attrs = {{}};
          const children = [];
          const classes = new Set();
          return {{
            tag,
            id,
            attrs,
            children,
            textContent: '',
            className: '',
            getAttribute(k) {{ return Object.prototype.hasOwnProperty.call(attrs, k) ? attrs[k] : null; }},
            setAttribute(k, v) {{ attrs[k] = String(v); }},
            appendChild(c) {{ children.push(c); return c; }},
            prepend(c) {{ children.unshift(c); return c; }},
            classList: {{
              toggle(name, force) {{ if (force) classes.add(name); else classes.delete(name); }},
              contains(name) {{ return classes.has(name); }},
            }},
          }};
        }}
        const accounts = makeEl('section', 'accounts');
        const yt = makeEl('strong', 'homeYoutubeStatus');
        const fb = makeEl('strong', 'homeFacebookStatus');
        const ig = makeEl('strong', 'homeInstagramStatus');
        yt.setAttribute('data-state', 'verified');
        fb.setAttribute('data-state', 'disconnected');
        ig.setAttribute('data-state', 'disconnected');
        const byId = {{ accounts, homeYoutubeStatus: yt, homeFacebookStatus: fb, homeInstagramStatus: ig }};
        const doc = {{
          getElementById(id) {{ return byId[id] || null; }},
          createElement(tag) {{
            const el = makeEl(tag);
            return new Proxy(el, {{
              set(target, prop, val) {{
                target[prop] = val;
                if (prop === 'id' && val) byId[val] = target;
                return true;
              }},
            }});
          }},
        }};
        const toolbar = api.mountAccountsToolbar(doc);
        const childTags = toolbar.children.map((c) => c.tag);
        const hasTabsExport = Object.prototype.hasOwnProperty.call(api, 'TABS');
        process.stdout.write(JSON.stringify({{
          hasTabsExport,
          childIds: toolbar.children.map((c) => c.id),
          childTags,
          badgeText: byId.accountsConnectionBadge.textContent,
          accountsTabAttr: accounts.getAttribute('data-accounts-tab'),
        }}));
        """
        data = _run_node(script)
        self.assertFalse(data["hasTabsExport"])
        self.assertEqual(data["childIds"], ["accountsConnectionBadge"])
        self.assertNotIn("button", data["childTags"])
        self.assertEqual(data["badgeText"], "الحسابات المتصلة: 1 من 3")
        self.assertIsNone(data["accountsTabAttr"])

        css = (CSS_DIR / "accounts_screen_v2.css").read_text(encoding="utf-8")
        self.assertNotIn(".ht-accounts-tabs", css)
        self.assertNotIn(".ht-accounts-tab-btn", css)
        self.assertIn(".ht-accounts-status-badge", css)

    def test_calendar_and_analytics_v2_cosmetic_controls_and_styles_are_removed(self) -> None:
        calendar_js = (JS_DIR / "calendar_screen_v2.js").read_text(encoding="utf-8")
        analytics_js = (JS_DIR / "analytics_screen_v2.js").read_text(encoding="utf-8")
        calendar_css = (CSS_DIR / "calendar_screen_v2.css").read_text(encoding="utf-8")
        analytics_css = (CSS_DIR / "analytics_screen_v2.css").read_text(encoding="utf-8")

        self.assertNotIn("calendarScreenToolbar", calendar_js)
        self.assertNotIn("data-calendar-filter", calendar_js)
        self.assertNotIn("data-calendar-view", calendar_js)
        self.assertNotIn(".ht-calendar-toolbar", calendar_css)
        self.assertNotIn(".ht-calendar-btn", calendar_css)

        self.assertNotIn("analyticsScreenToolbar", analytics_js)
        self.assertNotIn("analyticsRangeSummary", analytics_js)
        self.assertNotIn("30d", analytics_js)
        self.assertNotIn("آخر 30 يوماً", analytics_js)
        self.assertNotIn(".ht-analytics-toolbar", analytics_css)
        self.assertNotIn(".ht-analytics-range-btn", analytics_css)


if __name__ == "__main__":
    unittest.main()
