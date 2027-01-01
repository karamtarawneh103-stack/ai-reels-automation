import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { setTimeout as delay } from 'node:timers/promises';
import { chromium } from 'playwright';

const port = Number(process.env.HT_STUDIO_E2E_PORT || 8765);
const baseUrl = `http://127.0.0.1:${port}`;
const python = process.env.PYTHON || 'python3';
const expectedWorkspaces = [
  'dashboard',
  'studio',
  'drafts',
  'contentLibrary',
  'analytics',
  'calendar',
  'queue',
  'accounts',
  'platformInfo',
];
const expectedUiV2Ids = [
  'newPostFab',
  'homeQuickActions',
  'homeConnectionSummaryBadge',
  'contentTabs_studio',
  'contentTabs_contentLibrary',
  'accountsScreenToolbar',
  'accountsConnectionBadge',
];
const viewports = [
  { width: 1366, height: 900, label: 'desktop' },
  { width: 390, height: 844, label: 'mobile' },
];

const server = spawn(
  python,
  ['-m', 'uvicorn', 'control_api.main:app', '--host', '127.0.0.1', '--port', String(port), '--log-level', 'warning'],
  {
    cwd: process.cwd(),
    env: { ...process.env, PYTHONPATH: process.cwd(), PYTHONUNBUFFERED: '1' },
    stdio: ['ignore', 'ignore', 'pipe'],
  },
);

let serverStderr = '';
server.stderr.setEncoding('utf8');
server.stderr.on('data', (chunk) => {
  serverStderr += chunk;
});

async function waitForServer() {
  const deadline = Date.now() + 30_000;
  while (Date.now() < deadline) {
    if (server.exitCode !== null) {
      throw new Error(`HT STUDIO server exited before becoming healthy.\n${serverStderr}`);
    }
    try {
      const response = await fetch(`${baseUrl}/health`);
      if (response.ok) return;
    } catch {
      // The local server is still starting.
    }
    await delay(250);
  }
  throw new Error(`HT STUDIO server did not become healthy within 30 seconds.\n${serverStderr}`);
}

const fakeSupabase = String.raw`
(() => {
  const session = {
    access_token: 'e2e-dummy-session-token',
    refresh_token: 'e2e-dummy-refresh-token',
    token_type: 'bearer',
    expires_in: 3600,
    user: {
      id: '11111111-1111-4111-8111-111111111111',
      email: 'browser-smoke@example.invalid',
    },
  };
  window.supabase = {
    createClient() {
      return {
        auth: {
          getSession: async () => ({ data: { session }, error: null }),
          getUser: async () => ({ data: { user: session.user }, error: null }),
          onAuthStateChange(callback) {
            window.setTimeout(() => callback('INITIAL_SESSION', session), 0);
            return { data: { subscription: { unsubscribe() {} } } };
          },
          signInWithPassword: async () => ({ data: { session }, error: null }),
          signOut: async () => ({ error: null }),
          resetPasswordForEmail: async () => ({ error: null }),
          updateUser: async () => ({ data: { user: session.user }, error: null }),
        },
        storage: {
          from() {
            return {
              uploadToSignedUrl: async () => ({ data: { path: 'e2e/dummy' }, error: null }),
              createSignedUrl: async () => ({ data: { signedUrl: '' }, error: null }),
              remove: async () => ({ data: [], error: null }),
            };
          },
        },
      };
    },
  };
})();
`;

const apiFixtures = {
  '/api/v1/connections': { connections: [] },
  '/api/v1/studio/runtime-health': {
    status: 'ok',
    checked_at: '2026-12-28T18:45:00.000Z',
    scheduler: {
      status: 'idle',
      warning: false,
      message: 'لا توجد مهام نشر مستحقة الآن؛ الخمول طبيعي.',
      last_tick_at: '2026-12-28T18:00:00.000Z',
      last_outcome: 'no_op',
      last_outcome_label: 'لا يوجد منشور جاهز؛ الفحص اكتمل بنجاح',
    },
    accounts: [
      { platform: 'youtube', label: 'YouTube', status: 'connected', status_label: 'مرتبط' },
      { platform: 'facebook', label: 'Facebook', status: 'connected', status_label: 'مرتبط' },
      { platform: 'instagram', label: 'Instagram', status: 'connected', status_label: 'مرتبط' },
    ],
    account_attention_count: 0,
  },
  '/api/v1/studio/capabilities': {
    platforms: {
      youtube: { connection_status: 'disconnected' },
      facebook: { connection_status: 'disconnected' },
      instagram: { connection_status: 'disconnected' },
    },
  },
  '/api/v1/studio/drafts': { items: [] },
  '/api/v1/studio/media': { items: [] },
  '/api/v1/studio/workflow-state': {
    approvals: [],
    events: [],
    schedules: [],
    publish_jobs: [],
    persistence_mode: 'e2e',
    execution_mode: 'dry_run',
  },
  '/api/v1/content': { items: [], sources: [] },
  '/api/v1/platform-stats': {
    stats: {
      facebook: { status: 'unavailable' },
      instagram: { status: 'unavailable' },
    },
  },
  '/api/v1/youtube/channel': { channel: {} },
  '/api/v1/analytics': {
    platforms: {
      youtube: { status: 'setup_required', setup: 'youtube_analytics_api' },
      facebook: { status: 'unavailable' },
      instagram: { status: 'unavailable' },
    },
  },
};

function makeServerDraft(id, title, updatedAt) {
  return {
    id,
    title,
    asset_url: null,
    created_at: '2026-12-28T10:00:00.000Z',
    updated_at: updatedAt,
    payload_fingerprint: null,
    payload: {
      master_text: title,
      target_platforms: ['facebook'],
      scheduled_for: null,
      media: {
        media_type: 'none',
        asset_id: null,
        mime_type: null,
        size_mb: null,
        duration_sec: null,
        aspect_ratio: null,
        has_public_url: false,
        item_count: null,
      },
      variants: {
        facebook: {
          message: title,
          post_type: 'text',
          link_url: null,
          first_comment: null,
        },
      },
    },
  };
}

async function testDraftDeleteFlows(browser, errors) {
  const page = await browser.newPage({ viewport: { width: 1366, height: 900 } });
  const deleteRequests = [];
  const serverDrafts = [
    makeServerDraft('draft-delete-ok', 'مسودة للحذف العادي', '2026-12-28T12:03:00.000Z'),
    makeServerDraft('draft-delete-404', 'مسودة مؤرشفة مسبقاً', '2026-12-28T12:02:00.000Z'),
    makeServerDraft('draft-delete-500', 'مسودة يفشل حذفها', '2026-12-28T12:01:00.000Z'),
  ];

  // Exempt only the two expected HTTP 404/500 resource-load console messages in this test.
  page.on('console', (message) => {
    if (message.type() !== 'error') return;
    const text = message.text();
    if (/Failed to load resource:.*(404|500)/i.test(text)) return;
    errors.push(`[draft-delete] console: ${text}`);
  });
  page.on('pageerror', (error) => {
    errors.push(`[draft-delete] pageerror: ${error.message}`);
  });

  await page.route('**/*', async (route) => {
    const url = new URL(route.request().url());
    if (url.origin === baseUrl) return route.fallback();
    if (url.hostname === 'fonts.googleapis.com') {
      return route.fulfill({ status: 200, contentType: 'text/css', body: '' });
    }
    return route.fulfill({ status: 204, body: '' });
  });
  await page.route('**/static/vendor/supabase-js-2.121.0.umd.js', (route) =>
    route.fulfill({ status: 200, contentType: 'application/javascript', body: fakeSupabase }),
  );
  await page.route('**/api/**', async (route) => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    if (path === '/api/v1/studio/drafts' && request.method() === 'GET') {
      return route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ items: serverDrafts }),
      });
    }
    if (request.method() === 'DELETE' && path.startsWith('/api/v1/studio/drafts/')) {
      deleteRequests.push(path);
      if (path.endsWith('/draft-delete-ok')) {
        return route.fulfill({
          status: 200,
          contentType: 'application/json',
          body: JSON.stringify({ archived: true }),
        });
      }
      if (path.endsWith('/draft-delete-404')) {
        return route.fulfill({
          status: 404,
          contentType: 'application/json',
          body: JSON.stringify({ detail: 'المسودة غير موجودة.' }),
        });
      }
      if (path.endsWith('/draft-delete-500')) {
        return route.fulfill({
          status: 500,
          contentType: 'application/json',
          body: JSON.stringify({ detail: 'تعذر أرشفة المسودة.' }),
        });
      }
    }
    const body = apiFixtures[path] || {};
    return route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify(body),
    });
  });

  try {
    await page.goto(`${baseUrl}/#studio`, { waitUntil: 'domcontentloaded' });
    await page.waitForFunction(() => document.body.dataset.authState === 'authenticated', null, { timeout: 15_000 });
    await page.waitForFunction(
      () => document.querySelectorAll('#studioDraftList .studio-draft-item').length === 3,
      null,
      { timeout: 10_000 },
    );

    async function deleteDraftFromList(title) {
      await page.locator(`#studioDraftList button[aria-label="حذف المسودة ${title}"]`).click();
      const acceptButton = page.locator('.ht-confirm-accept');
      await acceptButton.waitFor({ state: 'visible', timeout: 5_000 });
      await acceptButton.click();
    }

    // 1. DELETE -> 200 removes the draft and issues exactly one DELETE request.
    await deleteDraftFromList('مسودة للحذف العادي');
    await page.waitForFunction(
      () => {
        const list = document.getElementById('studioDraftList');
        return (
          list &&
          list.querySelectorAll('.studio-draft-item').length === 2 &&
          !list.textContent.includes('مسودة للحذف العادي')
        );
      },
      null,
      { timeout: 5_000 },
    );
    assert.equal(
      deleteRequests.filter((path) => path === '/api/v1/studio/drafts/draft-delete-ok').length,
      1,
      'Expected exactly one DELETE request for the 200 draft.',
    );

    // 2. DELETE -> 404 removes the archived draft locally and shows the success notice.
    await deleteDraftFromList('مسودة مؤرشفة مسبقاً');
    await page.waitForFunction(
      () => {
        const list = document.getElementById('studioDraftList');
        const toasts = [...document.querySelectorAll('#htNotifyStack .ht-notify-toast.ht-notify-success')];
        return (
          list &&
          list.querySelectorAll('.studio-draft-item').length === 1 &&
          !list.textContent.includes('مسودة مؤرشفة مسبقاً') &&
          toasts.some((el) => el.textContent.includes('كانت هذه المسودة محذوفة من الخادم؛ أزلناها من القائمة.'))
        );
      },
      null,
      { timeout: 5_000 },
    );
    assert.equal(
      deleteRequests.filter((path) => path === '/api/v1/studio/drafts/draft-delete-404').length,
      1,
      'Expected exactly one DELETE request for the 404 draft.',
    );

    // 3. DELETE -> 500 keeps the draft in the list and surfaces an error notice.
    await deleteDraftFromList('مسودة يفشل حذفها');
    await page.waitForFunction(
      () =>
        [...document.querySelectorAll('#htNotifyStack .ht-notify-toast.ht-notify-error')].some((el) =>
          el.textContent.includes('تعذر أرشفة المسودة.'),
        ),
      null,
      { timeout: 5_000 },
    );
    const remainingText = await page.locator('#studioDraftList').textContent();
    assert.equal(
      await page.locator('#studioDraftList .studio-draft-item').count(),
      1,
      'Draft must remain in the list when DELETE returns 500.',
    );
    assert.ok(remainingText.includes('مسودة يفشل حذفها'), '500 draft title must still be rendered in the list.');
    assert.equal(
      deleteRequests.filter((path) => path === '/api/v1/studio/drafts/draft-delete-500').length,
      1,
      'Expected exactly one DELETE request for the 500 draft.',
    );
  } finally {
    await page.close();
  }
}

async function main() {
  await waitForServer();
  const browser = await chromium.launch({ headless: true });
  const errors = [];

  try {
    for (const viewport of viewports) {
      const page = await browser.newPage({ viewport });
      page.on('console', (message) => {
        if (message.type() === 'error') errors.push(`[${viewport.label}] console: ${message.text()}`);
      });
      page.on('pageerror', (error) => {
        errors.push(`[${viewport.label}] pageerror: ${error.message}`);
      });

      // Keep the test deterministic and offline: no real Supabase or platform calls.
      await page.route('**/*', async (route) => {
        const url = new URL(route.request().url());
        if (url.origin === baseUrl) return route.fallback();
        if (url.hostname === 'fonts.googleapis.com') {
          return route.fulfill({ status: 200, contentType: 'text/css', body: '' });
        }
        return route.fulfill({ status: 204, body: '' });
      });
      await page.route('**/static/vendor/supabase-js-2.121.0.umd.js', (route) =>
        route.fulfill({ status: 200, contentType: 'application/javascript', body: fakeSupabase }),
      );
      await page.route('**/api/**', async (route) => {
        const path = new URL(route.request().url()).pathname;
        const body = apiFixtures[path] || {};
        return route.fulfill({
          status: 200,
          contentType: 'application/json',
          body: JSON.stringify(body),
        });
      });

      await page.goto(baseUrl, { waitUntil: 'domcontentloaded' });
      await page.waitForFunction(() => document.body.dataset.authState === 'authenticated', null, { timeout: 15_000 });
      await page.waitForFunction(
        () => {
          const status = document.getElementById('homeSchedulerStatus');
          return status && status.dataset.state === 'idle' && status.textContent.includes('الخمول طبيعي');
        },
        null,
        { timeout: 10_000 },
      );
      const runtimeSummary = await page.locator('#homeRuntimeNotice').textContent();
      assert.ok(runtimeSummary.includes('لا توجد تنبيهات حالية'));
      assert.ok(await page.locator('#homeRuntimeRefresh').isVisible());

      await page.waitForFunction((ids) => ids.every((id) => Boolean(document.getElementById(id))), expectedUiV2Ids, {
        timeout: 10_000,
      });
      const fab = page.locator('#newPostFab');
      assert.equal(await fab.count(), 1, `New post CTA must exist at ${viewport.label}`);
      assert.equal(await fab.getAttribute('href'), '#studio');
      assert.equal(await page.locator('#homeQuickActions a').count(), 3);
      assert.equal(await page.locator('.primary-nav a[data-workspace="accounts"]').getAttribute('href'), '#accounts');
      assert.equal(await page.locator('#calendarScreenToolbar').count(), 0);
      assert.equal(await page.locator('#analyticsScreenToolbar').count(), 0);
      assert.equal(await page.locator('#analyticsRangeSummary').count(), 0);
      assert.equal(await page.locator('[data-accounts-tab-btn]').count(), 0);

      if (viewport.width === 390) {
        const mobileSidebar = await page.evaluate(() => {
          const sidebar = document.querySelector('aside.app-sidebar');
          const sidebarHeight = sidebar ? Math.round(sidebar.getBoundingClientRect().height) : 0;
          const visibleTops = [...document.querySelectorAll('.primary-nav > *')]
            .filter((el) => {
              const style = getComputedStyle(el);
              const rect = el.getBoundingClientRect();
              return style.display !== 'none' && style.visibility !== 'hidden' && rect.width > 0 && rect.height > 0;
            })
            .map((el) => el.getBoundingClientRect().top);
          const topSpread = visibleTops.length ? Math.max(...visibleTops) - Math.min(...visibleTops) : 0;
          return { sidebarHeight, visibleCount: visibleTops.length, topSpread };
        });
        assert.ok(
          mobileSidebar.sidebarHeight > 0 && mobileSidebar.sidebarHeight <= 120,
          `Mobile aside.app-sidebar height must be <= 120px (got ${mobileSidebar.sidebarHeight}px).`,
        );
        assert.ok(
          mobileSidebar.visibleCount > 0 && mobileSidebar.topSpread < 8,
          `Visible .primary-nav items must sit on one row at 390px (${JSON.stringify(mobileSidebar)}).`,
        );
      }

      if (viewport.width === 1366) {
        const mobileMoreDisplay = await page.evaluate(() => {
          const toggle = document.querySelector('.mobile-more-toggle');
          return toggle ? getComputedStyle(toggle).display : null;
        });
        assert.equal(
          mobileMoreDisplay,
          'none',
          `Desktop .mobile-more-toggle display must be none (got ${mobileMoreDisplay}).`,
        );
      }

      const actualIds = await page.locator('.workspace-section').evaluateAll((nodes) => nodes.map((node) => node.id));
      assert.deepEqual(
        [...actualIds].sort(),
        [...expectedWorkspaces].sort(),
        `Every expected workspace must exist exactly once at ${viewport.label} width.`,
      );

      for (const id of expectedWorkspaces) {
        const section = page.locator(`#${id}.workspace-section`);
        assert.equal(await section.count(), 1, `Missing or duplicate workspace section: ${id}`);

        await page.evaluate((workspace) => {
          window.location.hash = `#${workspace}`;
        }, id);
        await page.waitForFunction(
          (workspace) => {
            const element = document.getElementById(workspace);
            return element && !element.classList.contains('hidden') && getComputedStyle(element).display !== 'none';
          },
          id,
          { timeout: 5_000 },
        );

        if (id !== 'dashboard') {
          assert.ok(await fab.isVisible(), `New post CTA must be visible in ${id} at ${viewport.label}`);
        }

        const state = await section.evaluate((element) => {
          const rect = element.getBoundingClientRect();
          return {
            textLength: (element.innerText || '').trim().length,
            childCount: element.children.length,
            width: Math.round(rect.width),
            height: Math.round(rect.height),
          };
        });
        assert.ok(
          state.width > 0 && state.height > 0 && (state.textLength > 12 || state.childCount > 0),
          `Workspace is blank or has no layout: ${id} at ${viewport.label} (${JSON.stringify(state)}).`,
        );

        const layout = await page.evaluate(() => ({
          viewport: window.innerWidth,
          document: document.documentElement.scrollWidth,
          body: document.body.scrollWidth,
        }));
        assert.ok(
          layout.document <= layout.viewport + 1 && layout.body <= layout.viewport + 1,
          `Horizontal overflow in ${id} at ${viewport.label}: ${JSON.stringify(layout)}.`,
        );
      }

      if (viewport.label === 'desktop') {
        await page.locator('.primary-nav a[data-workspace="accounts"]').click();
        await page.waitForFunction(
          () => {
            const el = document.getElementById('accounts');
            return window.location.hash === '#accounts' && el && !el.classList.contains('hidden');
          },
          null,
          { timeout: 5_000 },
        );
        await fab.click();
        await page.waitForFunction(
          () => {
            const el = document.getElementById('studio');
            return window.location.hash === '#studio' && el && !el.classList.contains('hidden');
          },
          null,
          { timeout: 5_000 },
        );
      }

      await page.close();
    }

    await testDraftDeleteFlows(browser, errors);

    assert.deepEqual(errors, [], `Browser runtime errors were detected:\n${errors.join('\n')}`);
    const summary = `HT_STUDIO_BROWSER_SMOKE_OK: ${expectedWorkspaces.length} workspaces × ${viewports.length} viewports + UI v2 CTA/screen checks + draft delete 200/404/500 flows`;
    process.stdout.write(`${summary}; no console errors or horizontal overflow.\n`);
  } finally {
    await browser.close();
  }
}

main()
  .catch((error) => {
    process.stderr.write(`${error.stack || error}\n`);
    process.exitCode = 1;
  })
  .finally(() => {
    server.kill('SIGTERM');
  });
