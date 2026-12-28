import unittest
from pathlib import Path
import re
from fastapi.testclient import TestClient
from control_api.main import app

class DashboardUiTests(unittest.TestCase):
 def setUp(self): self.client=TestClient(app)
 def test_dashboard_references_external_assets(self):
  r=self.client.get("/"); self.assertEqual(r.status_code,200); self.assertIn('/static/css/app.css',r.text); self.assertIn('/static/js/app.js',r.text); self.assertNotIn('<style>',r.text)
 def test_static_assets_are_served_same_origin(self):
  css=self.client.get('/static/css/app.css'); js=self.client.get('/static/js/app.js'); self.assertEqual(css.status_code,200); self.assertIn('text/css',css.headers.get('content-type','')); self.assertEqual(js.status_code,200); self.assertIn('javascript',js.headers.get('content-type',''))
 def test_operations_workspaces_exist_without_live_publish_route(self):
  html=self.client.get('/').text
  for section in ('dashboard','contentLibrary','studio','calendar','queue','accounts'): self.assertIn(f'id="{section}"',html)
  for section in ('studio','calendar','queue'): self.assertIn(f'id="{section}" class="workspace-section hidden"',html)
  self.assertIn('id="contentSearch"',html); self.assertIn('id="contentTypeFilter"',html); self.assertIn('id="contentSort"',html); self.assertNotIn('id="publishNow"',html); self.assertNotIn('/api/v1/publish',html)
 def test_phase_1a_navigation_home_and_neutral_connection_states(self):
  html=self.client.get('/').text
  js=self.client.get('/static/js/app.js').text
  composer=self.client.get('/static/js/studio_composer.js').text
  workflow=self.client.get('/static/js/studio_workflow.js').text
  for section in ('dashboard','studio','contentLibrary','calendar','queue','accounts'):
   self.assertIn(f'<section id="{section}" class="workspace-section hidden">',html)
  for workspace in ('dashboard','studio','contentLibrary','calendar','queue','accounts'):
   self.assertIn(f'data-workspace="{workspace}"',html)
  self.assertIn('id="mobileMoreToggle"',html); self.assertIn('id="mobileMoreMenu"',html)
  self.assertIn('class="sidebar-owner-menu"',html); self.assertIn('data-owner-export',html)
  self.assertIn('data-owner-import',html); self.assertIn('data-owner-logout',html)
  css=self.client.get('/static/css/app.css').text
  self.assertIn('.primary-nav a[data-workspace=\"calendar\"]',css)
  self.assertIn('.mobile-more-menu:not([hidden])',css)
  self.assertIn('id="homeDraftSummary"',html); self.assertIn('id="homeDraftAction"',html)
  self.assertIn('id="homeUpcomingSummary"',html)
  self.assertIn('النشر الفعلي يتم بتأكيدك من الاستوديو',html)
  for stale in ('النشر الحي غير مفعّل','DRY_RUN فقط','Dry Run فقط','لا توجد عملية نشر حي','لا توجد عمليات نشر محتوى','خارج نطاق هذا الإصدار'): self.assertNotIn(stale,html)
  for platform in ('Youtube','Facebook','Instagram'): self.assertIn(f'id="home{platform}Status" data-state="loading">جارٍ التحميل…',html)
  self.assertIn('id="homeAccountsNotice"',html); self.assertIn("loading:'جارٍ التحميل…'",js); self.assertIn('fetchWhileServerWakes',js); self.assertIn('tokenExpiryDaysLeft',js)
  self.assertNotIn('النشر غير مفعّل',re.sub(r'\\u([0-9a-fA-F]{4})',lambda m:chr(int(m.group(1),16)),js))
  self.assertIn('فحص جاهزية المنشور',html)
  self.assertIn('disabled>فحص جاهزية المنشور',html)
  self.assertIn('activateWorkspace',js); self.assertIn('renderHomeFocus',js)
  self.assertIn('stale:',js)
  self.assertIn('permission_missing:',js)
  self.assertIn('temp_error:',js)
  self.assertIn('openDraft:loadDraft',composer)
  self.assertIn('فحص جاهزية المنشور',workflow)
  self.assertNotIn('اجتز Preflight',workflow)
  self.assertNotIn('نتيجة Preflight',workflow)
  self.assertNotIn('مرجع Preflight',workflow)
  self.assertNotIn("classList.toggle('ok',!!row)",js)

 def test_account_verification_is_explicit_read_only_and_ttl_limited(self):
  html=self.client.get('/').text
  js=self.client.get('/static/js/app.js').text
  main=(Path(__file__).resolve().parents[1]/'control_api'/'main.py').read_text(encoding='utf-8')
  service=(Path(__file__).resolve().parents[1]/'control_api'/'account_verification.py').read_text(encoding='utf-8')
  for platform in ('Youtube','Facebook','Instagram'):
   self.assertIn(f'id="verify{platform}"',html)
   self.assertIn('فحص اتصال للقراءة فقط؛ لا يعيد الربط ولا يطلب صلاحيات نشر',html)
   self.assertIn(f'id="connect{platform}" type="button" hidden',html)
  self.assertIn("const canReconnect=['needs_reconnect','stale','permission_missing','asset_unavailable','temp_error'].includes(state)",js)
  self.assertIn("connectButton.textContent=state==='disconnected'?connectButton.dataset.defaultLabel:'إعادة الربط'",js)
  self.assertIn('verificationRequestSequence++',js)
  self.assertIn('button.dataset.verifyRequest=String(requestId)',js)
  self.assertIn('if(button&&button.dataset.verifyRequest===String(requestId))',js)
  self.assertIn('if(!isCurrentAuthEpoch(epoch))button.disabled=true',js)
  self.assertIn('@app.post("/api/v1/accounts/{platform}/verify"',main)
  self.assertIn('verifyAccountConnection',js)
  self.assertIn('connectionVerificationTtlMs=900000',js)
  self.assertIn('VERIFICATION_TTL_SECONDS = 900',service)
  self.assertIn('TEMP_ERROR_TTL_SECONDS = 30',service)
  self.assertIn('asyncio.Lock()',service)
  self.assertIn('"publish_capability": "disabled_by_config"',service)
  load=js.split('async function loadConnections(token){',1)[1].split('async function disconnectConnection',1)[0]
  self.assertNotIn('/api/v1/accounts/',load)
  self.assertNotIn('verifyAccountConnection(',load)

 def test_library_handles_real_source_statuses_and_media_fallback(self):
  js=self.client.get('/static/js/app.js').text
  for marker in ('data.sources','reauthorization_required','permission_missing','معاينة الفيديو غير متاحة','filteredContent','skeleton-list'): self.assertIn(marker,js)
 def test_opening_screen_and_contact_footer_are_complete(self):
  html=self.client.get('/').text
  self.assertIn('id="openingScreen"',html)
  self.assertIn('class="opening-credit">فريق عمل منصة سهل</div>',html)
  self.assertIn('© 2026 جميع الحقوق محفوظة.',html)
  self.assertEqual(html.count('class="logo-char"'),14)
  self.assertEqual(html.count('class="logo-space"'),2)
  self.assertIn('\\u0625\\u0628\\u062f\\u0627\\u0639\\u0646\\u0627'.encode().decode('unicode_escape'),html)
  self.assertIn('id="contact"',html)
  self.assertIn('0798236349',html); self.assertIn('0791304605',html)
  self.assertIn('mailto:aa104@yahoo.com',html)
  self.assertIn('https://wa.me/962798236349',html); self.assertIn('https://wa.me/962791304605',html)
  self.assertIn('https://htst-d.web.app/',html)
  self.assertIn('rel="noopener noreferrer"',html)
  self.assertNotIn('../cdn-icons-png.flaticon.com',html)
  self.assertNotIn('???????',html)
  js=self.client.get('/static/js/app.js').text
  css=self.client.get('/static/css/app.css').text
  self.assertIn('copyContactNumber',js); self.assertIn('3400',js)
  self.assertIn('prefers-reduced-motion:reduce',css); self.assertIn('rgba(20,17,12,.96),rgba(11,13,17,.96)',css); self.assertIn('rgba(212,160,23,.45)',css); self.assertIn('#9e7308,#d4a017,#f5c542,#e85d22,#d4a017',css); self.assertIn('animation:gradientShift',css); self.assertIn('@keyframes logo-char-float',css); self.assertIn('backdrop-filter:blur(14px)',css); self.assertNotIn('#00bfff',css.lower())
 def test_header_swaps_brand_and_pill_and_uses_real_sidebar_logo(self):
  html=self.client.get('/').text
  css=self.client.get('/static/css/app.css').text
  self.assertIn('<div class="pill">HT STUDIO</div>',html)
  self.assertIn('<img class="sidebar-mark" alt="HT STUDIO" src="data:image/jpeg;base64,',html)
  self.assertNotIn('<span class="sidebar-mark">HT</span>',html)
  header_logo=re.search(r'<img class="mark" alt="HT Studio" src="([^"]+)"',html).group(1)
  sidebar_logo=re.search(r'<img class="sidebar-mark" alt="HT STUDIO" src="([^"]+)"',html).group(1)
  self.assertEqual(header_logo,sidebar_logo)
  self.assertIn('.top .brand{order:2;',css)
  self.assertIn('.top .pill{order:1}',css)
  self.assertIn('.top .mark{width:108px;height:108px;flex:0 0 108px',css)
  self.assertIn('.top .brand h1{font-size:40px',css)
  self.assertIn('.top .brand p{font-size:24px',css)
  self.assertIn('.sidebar-mark{display:block;width:44px;height:44px',css); self.assertIn('@media(max-width:1120px) and (min-width:801px)',css); self.assertIn('@media(max-width:800px){.top{flex-direction:column',css); self.assertIn('.top .pill{display:inline-flex',css); self.assertIn('@media(max-width:480px)',css); self.assertIn('.logo-text{direction:ltr;unicode-bidi:isolate;display:inline-flex}',css); self.assertIn('.sidebar-mark{max-width:44px;max-height:44px}',css); self.assertIn('@media(max-width:768px){.footer-content{grid-template-columns:1fr}',css); self.assertIn('.contact-method{flex-wrap:wrap;max-width:100%}',css)
 def test_studio_composer_assets_are_modular_and_server_synced(self):
  html=self.client.get('/').text
  for asset in ('studio_drafts.js','studio_previews.js','studio_payload.js','studio_composer.js'): self.assertIn(asset,html)
  for element in ('studioFacebookMessage','studioScheduleFor','studioCapabilities','studioPreflight','studioSaveDraft','studioDraftList','studioExportDrafts','studioImportDrafts'): self.assertIn(f'id="{element}"',html)
  for asset in ('studio_drafts.js','studio_previews.js','studio_payload.js','studio_composer.js'):
   response=self.client.get('/static/js/'+asset)
   self.assertEqual(response.status_code,200)
   self.assertIn('javascript',response.headers.get('content-type',''))
  drafts=self.client.get('/static/js/studio_drafts.js').text
  composer=self.client.get('/static/js/studio_composer.js').text
  previews=self.client.get('/static/js/studio_previews.js').text
  payload=self.client.get('/static/js/studio_payload.js').text
  self.assertIn('localStorage',drafts); self.assertIn('ht_studio_drafts_v1:',drafts); self.assertIn('QuotaExceededError',drafts); self.assertIn('prototype',drafts); self.assertIn('duplicate',drafts); self.assertIn('1 MB',drafts)
  self.assertIn('/api/v1/studio/preflight',composer); self.assertIn('buildPreflightPayload',composer); self.assertIn('HTStudioPayload.normalize',composer); self.assertIn('status===401',composer); self.assertNotIn('النشر غير مفعّل',composer); self.assertIn('صلاحيات النشر مكتملة',composer); self.assertIn('status===422',composer); self.assertIn('status===503',composer); self.assertIn('currentAccessToken(true)',composer); self.assertIn('requestEpoch',composer); self.assertIn('requestEpoch++',composer); self.assertIn("studioPreflight').disabled=true",composer); self.assertIn('ownerId!==ownerAtStart',composer); self.assertIn('initialFingerprint',composer); self.assertIn('payloadFingerprint',composer); self.assertIn('/api/v1/studio/approvals/',composer); self.assertIn('/dry-run',composer); self.assertNotIn('/api/v1/studio/dry-run',composer); self.assertIn('/api/v1/studio/drafts',composer); self.assertIn('requestApi',composer); self.assertIn('mergeRemote',composer); self.assertIn('persistence_mode',composer); self.assertIn('runDryRun',composer); self.assertIn('simulation_status',composer); self.assertIn('saved.asset_url===current.asset_url',composer)
  self.assertIn('normalize',payload); self.assertIn('fingerprint',payload); self.assertRegex(payload,r'asset_url\s*:\s*stableAssetUrl'); self.assertIn('assetUrl.trim()',payload); self.assertIn('/storage/v1/object/sign/',payload)
  self.assertIn('textContent',previews); self.assertNotIn('innerHTML',previews); self.assertIn('aspectRatio',previews)
  self.assertNotIn('/api/v1/publish',composer); self.assertNotIn('publishNow',html)
  self.assertIn('حفظ ومزامنة',html); self.assertIn('لم يتم التحقق من إمكانية الوصول',composer); self.assertIn('ليست مطابقة 1:1',html); self.assertIn('لم نتحقق شبكياً',html)
  self.assertNotIn('__htStudioGetSession',self.client.get('/static/js/app.js').text)
 def test_tactical_palette_preserves_original_opening_screen(self):
  css=self.client.get('/static/css/app.css').text
  html=self.client.get('/').text
  self.assertIn('--bg:#090B0E',css)
  self.assertIn('--accent:#E85D22',css)
  self.assertIn('rgba(212,160,23,.38)',css)
  self.assertIn('linear-gradient(135deg,#f5f1e8 0%,#e8dcc6 100%)',css)
  self.assertIn('display:flex;opacity:1;visibility:visible',css)
  self.assertIn('data-preview-mode="mobile"',html)
  self.assertIn('data-preview-mode="desktop"',html)
 def test_server_calendar_and_approval_gate_are_dry_run_only(self):
  html=self.client.get('/').text
  self.assertIn('studio_workflow.js',html); self.assertIn('studio_payload.js',html); self.assertIn('workflowStorageNotice',html)
  for element in ('calendarGrid','calendarUpcoming','approvalQueue','workflowEventLog','workflowPendingCount','workflowApprovedCount','workflowDryRunCount','automationScheduleList','publishJobList','workflowRefresh'): self.assertIn(f'id="{element}"',html)
  self.assertIn('DRY_RUN',html); self.assertIn('Supabase',html)
  self.assertIn('automationScheduleList',html); self.assertIn('publishJobList',html)
  response=self.client.get('/static/js/studio_workflow.js')
  self.assertEqual(response.status_code,200)
  script=response.text
  self.assertIn('ready_for_dry_run',script)
  self.assertIn('approval_requested',script)
  self.assertIn('dry_run_completed',script); self.assertIn('HTStudioComposer.runDryRun',script); self.assertIn('inFlightDryRuns',script); self.assertIn('ownerAtStart',script); self.assertIn('currentState=read()',script); self.assertIn('run.disabled=true',script); self.assertIn('simulation_only===true',script); self.assertIn('publish_attempted===false',script); self.assertIn('external_network_requests===0',script); self.assertIn('database_writes===0',script); self.assertIn('retry_safe===true',script); self.assertIn('latest.approvals=latest.approvals.slice(0,500)',script); self.assertIn('superseded',script); self.assertIn('scheduleFuture(draft)',script); self.assertIn('storageWarning',script); self.assertIn('missing_permissions',script); self.assertIn('function clearUI',script); self.assertIn('HTStudioPayload.fingerprint',script); self.assertIn('schedule_expired',script); self.assertIn('getFullYear()',script); self.assertIn('getMonth()',script); self.assertIn('getDate()',script); self.assertNotIn('toISOString().slice(0,10)',script); self.assertIn('PREFLIGHT_TTL_MS=15*60*1000',script); self.assertIn('draft_payload_fingerprint',script); self.assertIn('preflight_checked_at',script); self.assertIn('draft_payload_fingerprint_local',script); self.assertIn('preflight_idempotency_key',script); self.assertIn('loadRemoteWorkflow',script); self.assertIn('/api/v1/studio/workflow-state',script); self.assertIn('HTStudioPayload.fingerprint',script); self.assertIn('Object.create(null)',script); self.assertIn('raw.approvals.filter',script); self.assertIn('renderAutomation',script); self.assertIn('preflight_blocked',script); self.assertIn('approval.status',script); self.assertNotIn('row.approved_at=checkedAt',script)
  self.assertIn('localStorage',script)
  self.assertNotIn('fetch(',script)
  self.assertNotIn('/api/v1/publish',script)
  css=self.client.get('/static/css/app.css').text
  self.assertIn('.calendar-layout',css)
  self.assertIn('.approval-item',css)

 def test_authentication_has_a_dedicated_single_screen_layout(self):
  html=self.client.get('/').text
  css=self.client.get('/static/css/app.css').text
  js=self.client.get('/static/js/app.js').text
  for marker in ('id="authView"','id="authLoginMount"','id="authLogo"','ABOUT HT STUDIO PRODUCT DEVELOPMENT','data-auth-slide="youtube"','data-auth-slide="facebook"','data-auth-slide="instagram"','id="forgotPassword"','id="passwordToggle"','id="logoutBtn"'):
   self.assertIn(marker,html)
  self.assertNotIn('أدخل بريدك وكلمة المرور أول مرة.',html)
  self.assertIn('body:not(.authenticated) .app-shell{display:none!important}',css)
  self.assertIn('height:100dvh',css)
  self.assertIn('resetPasswordForEmail',js)
  self.assertIn('updateUser({password})',js)
  self.assertIn("document.body.classList.add('authenticated')",js)
  self.assertIn("document.body.classList.remove('authenticated')",js)
  self.assertIn('id="studioMediaFile"',html)
  composer=self.client.get('/static/js/studio_composer.js').text
  payload=self.client.get('/static/js/studio_payload.js').text
  self.assertIn('/api/v1/studio/media/upload-url',composer)
  self.assertIn('uploadToSignedUrl',composer)
  self.assertIn('asset_id:currentMediaAssetId',composer)
  self.assertIn('source.asset_id',payload)

 def test_auth_carousel_uses_local_art_and_mobile_viewport_has_no_scroll(self):
  html=self.client.get('/').text
  css=self.client.get('/static/css/app.css').text
  for platform in ('youtube','facebook','instagram'):
   self.assertIn(f'/static/assets/auth-{platform}.svg',html)
   asset=self.client.get(f'/static/assets/auth-{platform}.svg')
   self.assertEqual(asset.status_code,200)
   self.assertIn('image/svg+xml',asset.headers.get('content-type',''))
  self.assertIn('data-auth-prev',html); self.assertIn('data-auth-next',html)
  self.assertIn('.auth-slide-art img{display:block;width:100%;height:100%;object-fit:cover}',css)
  self.assertIn('.auth-frame{height:min(660px,calc(100dvh - 44px))',css)
  self.assertIn('.auth-view{padding:clamp(10px,2vw,22px)}',css)
  self.assertIn('.auth-view{padding:10px;overflow:hidden}',css)
  self.assertIn('.auth-slide-label{display:block;font-size:8px;line-height:1.4;margin:0 0 6px}',css)
  self.assertIn('.auth-slide h2{display:block;margin:0 0 8px;font-size:clamp(28px,3vw,42px)}',css)
  self.assertIn('.auth-frame{width:100%;height:calc(100dvh - 20px)',css)
  self.assertIn('@media(prefers-reduced-motion:reduce)',css)
  self.assertIn('body:not(.authenticated) .app-shell{display:none!important}',css)
  self.assertIn('aria-roledescription="عارض شرائح"',html)
  self.assertIn('aria-hidden="false"',html); self.assertIn('aria-hidden="true"',html)
  js=self.client.get('/static/js/app.js').text
  self.assertIn('authReducedMotion',js); self.assertIn('mouseenter',js); self.assertIn('focusin',js); self.assertIn("setAttribute('aria-current'",js); self.assertIn('MutationObserver',js)

 def test_header_sidebar_logout_and_footer_finishing_pass(self):
  html=self.client.get('/').text
  css=self.client.get('/static/css/app.css').text
  js=self.client.get('/static/js/app.js').text
  self.assertIn('<span class="top-mark-frame"><img class="mark" alt="HT Studio" src="data:image/jpeg;base64,',html)
  self.assertIn('id="logoutSidebarBtn"',html)
  self.assertIn('id="logoutBtn"',html)
  self.assertIn("$('logoutSidebarBtn').addEventListener('click',logout)",js)
  self.assertIn('.top-mark-frame::after',css)
  self.assertIn('.logo-space{display:inline-block;width:.45em',css)
  self.assertIn('.social-links a{width:100%;min-height:42px',css)
  self.assertIn('.contact-method{display:grid;grid-template-columns:minmax(0,1fr) auto auto',css)
  self.assertIn('.copy-toast{position:fixed',css)
  self.assertIn('#backToTop.near-footer{bottom:calc(var(--footer-visible-height,0px) + 18px)}',css)
  self.assertIn('#backToTop.near-footer-hidden{display:none!important}',css)
  self.assertIn('function syncBackToTopFooterOffset()',js)
  self.assertIn('function showCopyToast(message)',js)
  self.assertIn('footerObserver.observe(siteFooter)',js)

if __name__ == '__main__': unittest.main()
