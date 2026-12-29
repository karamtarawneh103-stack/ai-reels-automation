from __future__ import annotations

import json
import pathlib
import re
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


class TestScheduleTabsV2(unittest.TestCase):
    def test_nav_primary_cta_maps_queue_to_calendar_group_not_accounts(self) -> None:
        script = f"""
        const api = require({json.dumps(str(JS_DIR / "nav_primary_cta.js"))});
        function makeLink(ws) {{
          const attrs = {{ 'data-workspace': ws, href: '#' + ws }};
          const classes = new Set();
          return {{
            attrs,
            getAttribute(k) {{ return Object.prototype.hasOwnProperty.call(attrs, k) ? attrs[k] : null; }},
            setAttribute(k, v) {{ attrs[k] = String(v); }},
            classList: {{
              toggle(name, force) {{ if (force) classes.add(name); else classes.delete(name); }},
              contains(name) {{ return classes.has(name); }},
            }},
          }};
        }}
        const calendarLink = makeLink('calendar');
        const accountsLink = makeLink('accounts');
        const doc = {{
          querySelector(sel) {{
            if (sel === '.primary-nav [data-workspace="calendar"]') return calendarLink;
            if (sel === '.primary-nav [data-workspace="accounts"]') return accountsLink;
            return null;
          }},
        }};
        api.syncActiveNavGroup(doc, {{ hash: '#queue' }});
        const onQueue = {{
          calendarActive: calendarLink.classList.contains('is-current-group'),
          accountsActive: accountsLink.classList.contains('is-current-group'),
        }};
        api.syncActiveNavGroup(doc, {{ hash: '#calendar' }});
        const onCalendar = {{
          calendarActive: calendarLink.classList.contains('is-current-group'),
          accountsActive: accountsLink.classList.contains('is-current-group'),
        }};
        api.syncActiveNavGroup(doc, {{ hash: '#accounts' }});
        const onAccounts = {{
          calendarActive: calendarLink.classList.contains('is-current-group'),
          accountsActive: accountsLink.classList.contains('is-current-group'),
        }};
        process.stdout.write(JSON.stringify({{ onQueue, onCalendar, onAccounts }}));
        """
        data = _run_node(script)
        self.assertEqual(data["onQueue"], {"calendarActive": True, "accountsActive": False})
        self.assertEqual(data["onCalendar"], {"calendarActive": True, "accountsActive": False})
        self.assertEqual(data["onAccounts"], {"calendarActive": False, "accountsActive": True})

    def test_schedule_tabs_mount_before_section_head_and_sync_hash_and_aria_current(self) -> None:
        script = f"""
        const api = require({json.dumps(str(JS_DIR / "schedule_tabs_v2.js"))});
        function makeEl(tag, id = '', className = '') {{
          const attrs = {{}};
          const children = [];
          const listeners = {{}};
          const classes = new Set(className ? className.split(/\\s+/) : []);
          return {{
            tag,
            id,
            attrs,
            children,
            href: '',
            textContent: '',
            className,
            getAttribute(k) {{ return Object.prototype.hasOwnProperty.call(attrs, k) ? attrs[k] : null; }},
            setAttribute(k, v) {{ attrs[k] = String(v); }},
            removeAttribute(k) {{ delete attrs[k]; }},
            appendChild(c) {{ children.push(c); return c; }},
            prepend(c) {{ children.unshift(c); return c; }},
            insertBefore(newNode, refNode) {{
              const idx = children.indexOf(refNode);
              if (idx >= 0) children.splice(idx, 0, newNode);
              else children.unshift(newNode);
              return newNode;
            }},
            querySelector(sel) {{
              if (sel === 'div.section-head') {{
                return children.find((c) => c.tag === 'div' && c.className.split(/\\s+/).includes('section-head')) || null;
              }}
              return null;
            }},
            querySelectorAll(sel) {{
              if (sel === 'a[data-schedule-tab]') {{
                return children.filter((c) => c.tag === 'a' && c.getAttribute('data-schedule-tab'));
              }}
              return [];
            }},
            addEventListener(evt, fn) {{ listeners[evt] = fn; }},
            click() {{ if (listeners.click) listeners.click(); }},
            classList: {{
              toggle(name, force) {{ if (force) classes.add(name); else classes.delete(name); }},
              contains(name) {{ return classes.has(name); }},
            }},
          }};
        }}

        const calendar = makeEl('section', 'calendar');
        const calendarHead = makeEl('div', '', 'section-head');
        calendar.appendChild(calendarHead);

        const queue = makeEl('section', 'queue');
        const queueHead = makeEl('div', '', 'section-head');
        queue.appendChild(queueHead);

        const byId = {{ calendar, queue }};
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
        const winListeners = {{}};
        const win = {{
          location: {{ hash: '#calendar' }},
          addEventListener(evt, fn) {{ winListeners[evt] = fn; }},
        }};

        api.apply(doc, win);

        const calendarFirstChildId = calendar.children[0].id;
        const calendarSecondChildClass = calendar.children[1].className;
        const queueFirstChildId = queue.children[0].id;
        const queueSecondChildClass = queue.children[1].className;

        const calTabs = byId.scheduleTabs_calendar.children;
        const queueTabs = byId.scheduleTabs_queue.children;

        // Click "الموافقات والطابور" from calendar screen
        calTabs[1].click();
        const afterClickQueue = {{
          hash: win.location.hash,
          calTab0Current: calTabs[0].getAttribute('aria-current'),
          calTab1Current: calTabs[1].getAttribute('aria-current'),
          queueTab0Current: queueTabs[0].getAttribute('aria-current'),
          queueTab1Current: queueTabs[1].getAttribute('aria-current'),
        }};

        // Click "التقويم" from queue screen
        queueTabs[0].click();
        const afterClickCalendar = {{
          hash: win.location.hash,
          calTab0Current: calTabs[0].getAttribute('aria-current'),
          calTab1Current: calTabs[1].getAttribute('aria-current'),
          queueTab0Current: queueTabs[0].getAttribute('aria-current'),
          queueTab1Current: queueTabs[1].getAttribute('aria-current'),
        }};

        // Hashchange to #queue updates aria-current
        win.location.hash = '#queue';
        winListeners.hashchange();
        const afterHashChangeQueue = {{
          queueTab1Current: queueTabs[1].getAttribute('aria-current'),
          queueTab0Current: queueTabs[0].getAttribute('aria-current'),
        }};

        process.stdout.write(JSON.stringify({{
          calendarFirstChildId,
          calendarSecondChildClass,
          queueFirstChildId,
          queueSecondChildClass,
          labels: calTabs.map((t) => t.textContent),
          hrefs: calTabs.map((t) => t.href),
          afterClickQueue,
          afterClickCalendar,
          afterHashChangeQueue,
        }}));
        """
        data = _run_node(script)
        self.assertEqual(data["calendarFirstChildId"], "scheduleTabs_calendar")
        self.assertEqual(data["calendarSecondChildClass"], "section-head")
        self.assertEqual(data["queueFirstChildId"], "scheduleTabs_queue")
        self.assertEqual(data["queueSecondChildClass"], "section-head")
        self.assertEqual(data["labels"], ["التقويم", "الموافقات والطابور"])
        self.assertEqual(data["hrefs"], ["#calendar", "#queue"])
        self.assertEqual(
            data["afterClickQueue"],
            {
                "hash": "#queue",
                "calTab0Current": None,
                "calTab1Current": "page",
                "queueTab0Current": None,
                "queueTab1Current": "page",
            },
        )
        self.assertEqual(
            data["afterClickCalendar"],
            {
                "hash": "#calendar",
                "calTab0Current": "page",
                "calTab1Current": None,
                "queueTab0Current": "page",
                "queueTab1Current": None,
            },
        )
        self.assertEqual(
            data["afterHashChangeQueue"],
            {"queueTab1Current": "page", "queueTab0Current": None},
        )

    def test_schedule_tabs_css_scoped_to_v3_and_tokens_only(self) -> None:
        css = (CSS_DIR / "schedule_tabs_v2.css").read_text(encoding="utf-8")
        css_no_comments = re.sub(r"/\*.*?\*/", "", css, flags=re.DOTALL)
        self.assertNotIn("!important", css_no_comments.lower())
        self.assertEqual(re.findall(r"#[0-9a-fA-F]{3,8}\b", css_no_comments), [])
        self.assertNotIn("var(--ht-", css_no_comments)
        self.assertIn("var(--v3-", css_no_comments)
        for line in css_no_comments.splitlines():
            stripped = line.strip()
            if stripped.endswith("{") and not stripped.startswith("@media"):
                header = stripped[:-1].strip()
                for sel in header.split(","):
                    self.assertTrue(
                        sel.strip().startswith(':root[data-ui="v3"]'),
                        f'Selector must start with :root[data-ui="v3"]: {sel!r}',
                    )


if __name__ == "__main__":
    unittest.main()
