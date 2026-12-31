(()=>{ 'use strict';
const SUPABASE_URL='https://tegpimletlqpubxkzqap.supabase.co';
const SUPABASE_ANON_KEY='sb_publishable_APrHmvHOJBMnpX9ADpWSqw_mP8lYnda';
const client=window.supabase.createClient(SUPABASE_URL,SUPABASE_ANON_KEY,{auth:{persistSession:true,autoRefreshToken:true,detectSessionInUrl:true}});
window.HTStudioStorage={uploadToSignedUrl:(path,token,file)=>client.storage.from('studio-media').uploadToSignedUrl(path,token,file,{contentType:file.type,upsert:false})};
const $=id=>document.getElementById(id);
const loginSection=$('login');
if(loginSection&&$('authLoginMount'))$('authLoginMount').appendChild(loginSection);
const authLogo=$('authLogo'),existingLogo=document.querySelector('.top .mark');
if(authLogo&&existingLogo)authLogo.src=existingLogo.src;
document.body.classList.remove('authenticated');

const platformNames={youtube:'YouTube',facebook:'Facebook Page',instagram:'Instagram Professional'};
let authState='checking',authEpoch=0,activeSession=null,dashboardDataCleared=false,verificationRequestSequence=0,recoveryGuard=(()=>{const params=new URLSearchParams(location.search),hash=new URLSearchParams(String(location.hash||'').replace(/^#/,''));let pending=false;try{pending=sessionStorage.getItem('ht_studio_recovery_pending')==='1'}catch(_){}return pending||params.get('type')==='recovery'||hash.get('type')==='recovery'})();
let resetCooldownUntil=0;
window.HTStudioRuntimeHealth?.configure({
 getSession:async()=>{const {data,error}=await client.auth.getSession();if(error)throw error;return data.session},
 isAuthenticated:()=>authState==='authenticated'&&!!activeSession?.access_token
});
function authSnapshot(){return authEpoch}
function isCurrentAuthEpoch(epoch){return epoch===authEpoch&&authState==='authenticated'&&!!activeSession?.access_token}
function setAuthState(state){authState=state;document.body.dataset.authState=state}
function alertBox(id,msg){const el=$(id);el.textContent=msg;el.style.display='block'}
function clearAlert(id){const el=$(id);if(el)el.style.display='none'}
const workspaceIds=new Set(['dashboard','studio','drafts','contentLibrary','analytics','calendar','queue','accounts','platformInfo']);
const workspaceTitles={dashboard:'الرئيسية',studio:'الاستوديو',drafts:'المسودات',contentLibrary:'المكتبة',analytics:'التحليلات',calendar:'التقويم',queue:'العمليات',accounts:'الحسابات',platformInfo:'عن المنصة'};
let contentLoadState='idle';
function isAuthCallbackHash(hash){const value=String(hash||'');return /(?:^|[&#])(?:access_token|refresh_token|error|error_description)=/i.test(value)||/(?:^|[&#])type=recovery(?:&|$)/i.test(value)}
const workspaceAliases={about:'platformInfo',contact:'platformInfo'};
function workspaceFromHash(hash){if(isAuthCallbackHash(hash))return 'dashboard';const candidate=String(hash||'').replace(/^#/,'');const target=workspaceAliases[candidate]||candidate;return workspaceIds.has(target)?target:'dashboard'}
function activateWorkspace(id,updateUrl=true){
 const target=workspaceIds.has(id)?id:'dashboard';
 document.querySelectorAll('.workspace-section').forEach(section=>section.classList.toggle('hidden',section.id!==target));
 document.querySelectorAll('[data-workspace-link]').forEach(link=>{if(link.dataset.workspace===target)link.setAttribute('aria-current','page');else link.removeAttribute('aria-current')});
 document.title=workspaceTitles[target]+' | HT STUDIO';
 if(target==='contentLibrary'&&contentLoadState==='idle'&&authState==='authenticated')loadContent();
 try{document.dispatchEvent(new CustomEvent('htstudio:workspace',{detail:{id:target,authenticated:authState==='authenticated'}}))}catch(_){}
 if(updateUrl&&!isAuthCallbackHash(location.hash)&&location.hash!=='#'+target)location.hash=target;
 const menu=$('mobileMoreMenu'),toggle=$('mobileMoreToggle');if(menu)menu.hidden=true;if(toggle)toggle.setAttribute('aria-expanded','false');
 window.scrollTo({top:0,behavior:'auto'});
}
function renderHomeFocus(){
 const summary=$('homeDraftSummary'),action=$('homeDraftAction'),upcoming=$('homeUpcomingSummary');
 if(!summary||!action)return;
 const rows=(window.HTStudioDrafts?.list?.()||[]).slice().sort((a,b)=>String(b.updated_at||'').localeCompare(String(a.updated_at||'')));
 const latest=rows[0]||null;
 if(latest){
  summary.textContent='آخر مسودة: '+(latest.title||'مسودة بدون عنوان')+' · '+(latest.updated_at?new Date(latest.updated_at).toLocaleString('ar-JO'):'تاريخ الحفظ غير متاح');
  action.textContent='متابعة آخر مسودة';
  action.onclick=()=>{window.HTStudioComposer?.openDraft?.(latest.id);activateWorkspace('studio')};
 }else{
  summary.textContent='لا توجد مسودة محلية محفوظة على هذا المتصفح.';
  action.textContent='إنشاء منشور';
  action.onclick=()=>activateWorkspace('studio');
 }
 const now=Date.now(),future=rows.map(row=>({row,time:Date.parse(row.payload?.scheduled_for||'')})).filter(item=>Number.isFinite(item.time)&&item.time>now).sort((a,b)=>a.time-b.time)[0];
 if(upcoming)upcoming.textContent=future?'مسودة «'+(future.row.title||'بدون عنوان')+'» · '+new Date(future.time).toLocaleString('ar-JO')+' · موعد محلي فقط.':'لا توجد مواعيد محلية محفوظة.';
}
window.HTStudioHome={refresh:renderHomeFocus};
function renderHomePlatformStatuses(){
 const pairs=[['youtube','homeYoutubeStatus'],['facebook','homeFacebookStatus'],['instagram','homeInstagramStatus']];
 pairs.forEach(([platform,target])=>{const source=$(platform+'Status'),dest=$(target);if(!dest)return;dest.textContent=source?.textContent||'غير معروف';dest.classList.toggle('ok',source?.dataset.state==='verified');dest.dataset.state=source?.dataset.state||'unknown'});
}
function initializeWorkspaceNavigation(){
 document.querySelectorAll('[data-workspace-link]').forEach(link=>link.addEventListener('click',event=>{event.preventDefault();activateWorkspace(link.dataset.workspace)}));
 const toggle=$('mobileMoreToggle'),menu=$('mobileMoreMenu');
 if(toggle&&menu)toggle.addEventListener('click',()=>{menu.hidden=!menu.hidden;toggle.setAttribute('aria-expanded',String(!menu.hidden))});
 document.querySelectorAll('[data-owner-export]').forEach(button=>button.addEventListener('click',()=>window.HTStudioComposer?.exportDrafts?.()));
 document.querySelectorAll('[data-owner-import]').forEach(input=>input.addEventListener('change',()=>window.HTStudioComposer?.importDrafts?.(input.files?.[0],input.id)));
 document.querySelectorAll('[data-owner-logout]').forEach(button=>{if(button.id!=='logoutSidebarBtn')button.addEventListener('click',logout)});
 window.addEventListener('hashchange',()=>{if(document.body.classList.contains('authenticated')&&!isAuthCallbackHash(location.hash))activateWorkspace(workspaceFromHash(location.hash),false)});
}
function clearRecoveryMarker(){recoveryGuard=false;try{sessionStorage.removeItem('ht_studio_recovery_pending')}catch(_){}}
function persistRecoveryMarker(){try{sessionStorage.setItem('ht_studio_recovery_pending','1');return true}catch(_){return false}}
function clearRecoveryUrlAfterSdkCapture(){try{const url=new URL(window.location.href||window.location.origin+window.location.pathname+window.location.search+window.location.hash),hashParams=new URLSearchParams(String(url.hash||'').replace(/^#/,''));let changed=false;if(url.searchParams.get('type')==='recovery'){url.searchParams.delete('type');url.searchParams.delete('code');changed=true}if(hashParams.get('type')==='recovery'){url.hash='';changed=true}if(changed)history.replaceState({},'',url.pathname+url.search+url.hash)}catch(_){}}
window.HTStudioAuthStatus=()=>Object.freeze({state:authState,epoch:authEpoch,recoveryGuard});
function showAuthView(){document.title='HT STUDIO | تسجيل الدخول';document.body.classList.remove('authenticated');document.querySelectorAll('.workspace-section').forEach(section=>section.classList.add('hidden'));$('login').classList.remove('hidden');$('authLoginMount').classList.remove('hidden');$('authRecovery').classList.add('hidden');$('email').value='';$('password').value='';$('newPassword').value='';$('password').type='password';if($('passwordToggle')){$('passwordToggle').setAttribute('aria-pressed','false');$('passwordToggle').textContent='إظهار'}clearAlert('loginError');clearAlert('dataError')}
function clearDashboardData(){dashboardDataCleared=true;verificationRequestSequence++;try{document.dispatchEvent(new CustomEvent('htstudio:session-cleared'))}catch(_){}document.querySelectorAll('.account-avatar,#contentItems img,#contentItems video,#contentItems iframe').forEach(node=>{try{node.pause?.();node.removeAttribute('src');node.removeAttribute('poster');node.load?.()}catch(_){}});document.querySelectorAll('.account-avatar').forEach(node=>{node.style.display='none'});if($('contentPlatformTabs'))$('contentPlatformTabs').replaceChildren();['youtubeSubscribers','youtubeVideos','youtubeViews','facebookFollowers','facebookPageName','facebookStatsStatus','instagramFollowers','instagramMediaCount','instagramName'].forEach(id=>{if($(id))$(id).textContent='—'});['youtubeStatus','facebookStatus','instagramStatus'].forEach(id=>{if($(id)){$(id).textContent='غير مرتبط';$(id).classList.remove('ok');$(id).dataset.state='missing'}});['verifyYoutube','verifyFacebook','verifyInstagram'].forEach(id=>{if($(id)){$(id).disabled=true;$(id).textContent='تحقق الآن';$(id).dataset.verifyRequest=''}});['connectYoutube','connectFacebook','connectInstagram'].forEach(id=>{if($(id))$(id).hidden=true});renderHomePlatformStatuses();['youtubeMeta','facebookMeta','instagramMeta'].forEach(id=>{if($(id))$(id).textContent='لا توجد بيانات اتصال بعد'});if($('connectionList'))$('connectionList').innerHTML='<div class="empty">سجّل الدخول لعرض الاتصالات.</div>';if($('contentSources'))$('contentSources').replaceChildren();contentLoadState='idle';if($('contentItems'))$('contentItems').innerHTML='<div class="empty">سجّل الدخول لعرض مكتبة المحتوى.</div>';if($('contentPager'))$('contentPager').replaceChildren();if($('studioCapabilities'))$('studioCapabilities').textContent='سجّل الدخول لعرض حالة الاتصالات.';if($('studioPreflightResult'))$('studioPreflightResult').replaceChildren();if($('studioSaveState'))$('studioSaveState').textContent='لا توجد جلسة نشطة';if($('studioDraftCount'))$('studioDraftCount').textContent='0';if($('studioDraftList'))$('studioDraftList').innerHTML='<div class="empty">سجّل الدخول لعرض المسودات المحلية.</div>';if($('homeAccountsNotice')){$('homeAccountsNotice').replaceChildren();$('homeAccountsNotice').hidden=true}if($('userLabel'))$('userLabel').textContent=''}
function clearSensitiveSessionUi(){['email','password','newPassword'].forEach(id=>{if($(id))$(id).value=''});if($('password'))$('password').type='password';if($('passwordToggle')){$('passwordToggle').setAttribute('aria-pressed','false');$('passwordToggle').textContent='إظهار'}['loginError','dataError'].forEach(clearAlert);document.querySelectorAll('#studioMediaPreview img,#studioMediaPreview video').forEach(node=>{try{node.pause?.();node.removeAttribute('src');node.load?.()}catch(_){}});if($('studioMediaPreview'))$('studioMediaPreview').replaceChildren();if($('studioMediaState'))$('studioMediaState').textContent='لا يوجد ملف مرفوع بعد';clearDashboardData()}
function showDashboard(session){if(!session?.user?.id||!session.access_token||recoveryGuard)return;const sameUser=authState==='authenticated'&&activeSession?.user?.id===session.user.id;if(activeSession?.user?.id&&activeSession.user.id!==session.user.id)authEpoch++;activeSession=session;setAuthState('authenticated');document.body.classList.add('authenticated');window.HTStudioRuntimeHealth?.start(session.access_token);if(sameUser&&!dashboardDataCleared){window.HTStudioComposer?.updateAccessToken?.(session.access_token);return;}$('authRecovery').classList.add('hidden');$('authLoginMount').classList.remove('hidden');$('password').value='';$('password').type='password';if($('passwordToggle')){$('passwordToggle').setAttribute('aria-pressed','false');$('passwordToggle').textContent='إظهار'}$('userLabel').textContent=session.user.email||'حسابك';window.HTStudioComposer?.setUser(session.user.id,session.access_token,async()=>{const {data,error}=await client.auth.getSession();if(error)throw error;return data.session});window.HTStudioWorkflow?.setUser(session.user.id);$('login').classList.add('hidden');$('dashboard').classList.remove('hidden');activateWorkspace(workspaceFromHash(location.hash),false);dashboardDataCleared=false;renderHomeFocus();loadConnections(session.access_token,authSnapshot())}
async function login(){clearAlert('loginError');const email=$('email').value.trim(),password=$('password').value;$('password').type='password';if($('passwordToggle')){$('passwordToggle').setAttribute('aria-pressed','false');$('passwordToggle').textContent='إظهار'}if(!email||!password){alertBox('loginError','أدخل البريد الإلكتروني وكلمة المرور.');return}const epoch=authSnapshot();$('loginBtn').disabled=true;try{const {data,error}=await client.auth.signInWithPassword({email,password});if(epoch!==authEpoch||recoveryGuard)return;if(error)throw error;if(!data.session)throw new Error('لم يتم إنشاء جلسة دخول.');showDashboard(data.session)}catch(e){if(epoch===authEpoch)alertBox('loginError',e.message||'حدث خطأ أثناء تسجيل الدخول.')}finally{if(epoch===authEpoch)$('loginBtn').disabled=false}}
function formatCount(value){if(value===null||value===undefined||value==='')return '—';const n=Number(value);return Number.isFinite(n)?new Intl.NumberFormat('ar').format(n):String(value)}
// Account figures are asked for right after sign-in or on returning from account linking, when the
// session token may just have been replaced or the session check may be briefly unavailable.
// Ask once more with the current session before the tiles fall back to «غير متاح».
async function fetchWithCurrentSession(url,token,epoch){
 const response=await fetch(url,{headers:{Authorization:'Bearer '+token}});
 if(![401,502,503,504].includes(response.status))return response;
 await new Promise(resolve=>window.setTimeout(resolve,1200));
 if(!isCurrentAuthEpoch(epoch))return response;
 const {data}=await client.auth.getSession();
 const fresh=data?.session?.access_token;
 if(!fresh||!isCurrentAuthEpoch(epoch))return response;
 return fetch(url,{headers:{Authorization:'Bearer '+fresh}});
}
async function loadYoutubeStats(token){const epoch=authSnapshot();try{if(!isCurrentAuthEpoch(epoch))return;if(!token){const {data,error}=await client.auth.getSession();if(error)throw error;if(!isCurrentAuthEpoch(epoch))return;token=data.session?.access_token}const r=await fetchWithCurrentSession('/api/v1/youtube/channel',token,epoch);const data=await r.json();if(!isCurrentAuthEpoch(epoch))return;if(!r.ok)throw new Error(data.detail||'تعذر تحميل إحصائيات YouTube');const c=data.channel||{};setProfileImage("youtube",c.thumbnail_url||c.profile_image_url);$('youtubeSubscribers').textContent=c.hidden_subscriber_count?'مخفي':formatCount(c.subscriber_count);$('youtubeVideos').textContent=formatCount(c.video_count);$('youtubeViews').textContent=formatCount(c.view_count)}catch(e){if(!isCurrentAuthEpoch(epoch))return;$('youtubeSubscribers').textContent='—';$('youtubeVideos').textContent='—';$('youtubeViews').textContent='غير متاح'}}
const profileImages={youtube:"",facebook:"",instagram:""};
let contentState={items:[],sources:[],platform:'youtube',page:1,search:'',type:'all',sort:'newest'};
const sourceLabels={available:'متاح',reauthorization_required:'يتطلب إعادة ربط',permission_missing:'صلاحية غير متاحة',provider_error:'خطأ من المنصة',unavailable:'غير متاح'};
function contentType(item){const t=String(item.media_type||'').toLowerCase();if(t.includes('video')||item.platform==='youtube')return 'video';if(t.includes('image')||item.media_url||item.thumbnail_url)return 'image';return 'text'}
function renderContentSources(){const host=$('contentSources');if(!host)return;const sources=contentState.sources.filter(x=>x.platform===contentState.platform);if(!sources.length){host.innerHTML='';return}host.innerHTML=sources.map(source=>{const state=String(source.status||'unavailable');return '<div class="source-status '+escapeHtml(state)+'"><span class="source-dot"></span><strong>'+escapeHtml(source.account_name||platformNames[source.platform]||source.platform)+'</strong><span>'+escapeHtml(sourceLabels[state]||'حالة غير معروفة')+'</span>'+(source.items_returned!=null?'<small>'+formatCount(source.items_returned)+' عنصر</small>':'')+'</div>'}).join('')}
function filteredContent(){let rows=contentState.items.filter(x=>x.platform===contentState.platform);if(contentState.search){const q=contentState.search.toLocaleLowerCase();rows=rows.filter(x=>[x.text,x.description,x.account_name,x.title].some(v=>String(v||'').toLocaleLowerCase().includes(q)))}if(contentState.type!=='all')rows=rows.filter(x=>contentType(x)===contentState.type);rows.sort((a,b)=>{const av=String(a.created_at||''),bv=String(b.created_at||'');return contentState.sort==='oldest'?av.localeCompare(bv):bv.localeCompare(av)});return rows}
function renderContent(){const tabs=$('contentPlatformTabs'),box=$('contentItems'),pager=$('contentPager');const platforms=[['youtube','YouTube'],['facebook','Facebook · نشمي أونلاين'],['instagram','Instagram']];tabs.innerHTML=platforms.map(([id,label])=>'<button class="secondary '+(contentState.platform===id?'active':'')+'" data-platform="'+id+'">'+label+'</button>').join('');tabs.querySelectorAll('button').forEach(b=>b.addEventListener('click',()=>{contentState.platform=b.dataset.platform;contentState.page=1;renderContent()}));renderContentSources();const filtered=filteredContent();const pages=Math.max(1,Math.ceil(filtered.length/10));contentState.page=Math.min(contentState.page,pages);const shown=filtered.slice((contentState.page-1)*10,contentState.page*10);if(!shown.length){const issue=contentState.sources.some(x=>x.platform===contentState.platform&&x.status!=='available');box.innerHTML='<div class="empty">'+(issue?'لا توجد عناصر قابلة للعرض من المصدر الحالي. راجع حالة الاتصال أو الصلاحيات أعلاه.':'لا توجد منشورات فعلية تطابق عوامل البحث الحالية.')+'</div>';pager.innerHTML='';return}box.innerHTML='<div class="content-grid">'+shown.map(item=>{const rawBody=String(item.text||item.description||'').split(/\r?\n\s*Footage credits\s*:/i)[0].split(/\r?\n/).filter(l=>!/pixabay\.com\/videos\/|pixabay content license/i.test(l)).join('\n').trim();const body=escapeHtml(rawBody);const metrics=[];if(item.view_count!=null)metrics.push('<span>👁 '+formatCount(item.view_count)+'</span>');if(item.like_count!=null)metrics.push('<span>❤ '+formatCount(item.like_count)+'</span>');if(item.comments_count!=null)metrics.push('<span>💬 '+formatCount(item.comments_count)+'</span>');if(item.shares_count!=null)metrics.push('<span>↗ '+formatCount(item.shares_count)+'</span>');const metricsHtml=metrics.length?'<div class="content-metrics">'+metrics.join('')+'</div>':'';const date=escapeHtml(item.created_at||'');const url=typeof item.permalink==='string'&&item.permalink.startsWith('https://')?item.permalink:'';const raw=item.media_url||item.thumbnail_url||'';const mediaUrl=typeof raw==='string'&&raw.startsWith('https://')?escapeHtml(raw):'';const type=String(item.media_type||'').toLowerCase();let media='';if(contentState.platform==='youtube'&&/^[a-zA-Z0-9_-]{11}$/.test(String(item.id||'')))media='<iframe src="https://www.youtube-nocookie.com/embed/'+encodeURIComponent(item.id)+'?enablejsapi=1&origin='+encodeURIComponent(location.origin)+'" title="فيديو YouTube" loading="lazy" allow="accelerometer; autoplay; clipboard-write; encrypted-media; gyroscope; picture-in-picture; web-share" allowfullscreen></iframe>';else if(type.includes('video')&&contentState.platform==='facebook'&&item.media_embed_url)media='<iframe src="https://www.facebook.com/plugins/video.php?href='+encodeURIComponent(item.media_embed_url)+'&show_text=false&width=560" title="فيديو Facebook" loading="lazy" allow="autoplay; clipboard-write; encrypted-media; picture-in-picture; web-share" allowfullscreen></iframe>';else if(mediaUrl&&type.includes('video'))media='<video controls playsinline preload="metadata" poster="'+mediaUrl+'" src="'+mediaUrl+'"></video>';else if(mediaUrl)media='<img src="'+mediaUrl+'" alt="معاينة المحتوى" loading="lazy" referrerpolicy="no-referrer">';else if(type.includes('video'))media='<div class="media-fallback"><strong>معاينة الفيديو غير متاحة</strong><span>لم يوفّر المصدر رابط تشغيل أو تضمين صالحاً لهذا العنصر.</span></div>';return '<article class="content-item"><div class="row" style="justify-content:space-between"><strong>'+escapeHtml(item.account_name||platformNames[item.platform]||item.platform)+'</strong><span class="muted">'+date+'</span></div>'+media+'<p>'+body+'</p>'+metricsHtml+(url?'<a href="'+url+'" target="_blank" rel="noopener noreferrer" style="color:var(--blue)">فتح المنشور الأصلي</a>':'')+'</article>'}).join('')+'</div>';pager.innerHTML='<button class="secondary" id="contentPrev" '+(contentState.page<=1?'disabled':'')+'>السابق</button><span class="muted">صفحة '+contentState.page+' من '+pages+' · '+filtered.length+' منشور</span><button class="secondary" id="contentNext" '+(contentState.page>=pages?'disabled':'')+'>التالي</button>';initializeYoutubePlayers();box.querySelectorAll('video').forEach(v=>v.addEventListener('play',()=>pauseOtherPlayers(v)));if($('contentPrev'))$('contentPrev').onclick=()=>{contentState.page--;renderContent()};if($('contentNext'))$('contentNext').onclick=()=>{contentState.page++;renderContent()}}
async function loadContent(token){const epoch=authSnapshot(),box=$('contentItems');if(!isCurrentAuthEpoch(epoch))return;contentLoadState='loading';box.innerHTML='<div class="skeleton-list"><div class="skeleton-card"></div><div class="skeleton-card"></div></div>';if($('contentSources'))$('contentSources').innerHTML='';try{if(!token){const {data,error}=await client.auth.getSession();if(error)throw error;if(!isCurrentAuthEpoch(epoch))return;token=data.session?.access_token}const r=await fetch('/api/v1/content',{headers:{Authorization:'Bearer '+token}});const data=await r.json();if(!isCurrentAuthEpoch(epoch))return;if(!r.ok)throw new Error(r.status===403?'هذا الحساب غير مخوّل بالدخول إلى HT STUDIO.':data.detail||'تعذر تحميل مكتبة المحتوى');contentState.items=Array.isArray(data.items)?data.items:[];contentState.sources=Array.isArray(data.sources)?data.sources:[];contentLoadState='loaded';renderContent()}catch(e){if(!isCurrentAuthEpoch(epoch))return;contentLoadState='idle';box.innerHTML='<div class="empty">تعذر تحميل المحتوى: '+escapeHtml(e.message||'خطأ غير معروف')+'</div>'}}
async function loadPlatformStats(token){const epoch=authSnapshot();try{if(!isCurrentAuthEpoch(epoch))return;if(!token){const {data,error}=await client.auth.getSession();if(error)throw error;if(!isCurrentAuthEpoch(epoch))return;token=data.session?.access_token}const r=await fetchWithCurrentSession('/api/v1/platform-stats',token,epoch);const data=await r.json();if(!isCurrentAuthEpoch(epoch))return;if(!r.ok)throw new Error(data.detail||'stats');const s=data.stats||{},fb=s.facebook||{},ig=s.instagram||{};setProfileImage("facebook",fb.profile_image_url);setProfileImage("instagram",ig.profile_image_url);$('facebookFollowers').textContent=fb.followers==null?'غير متاح':formatCount(fb.followers);$('facebookPageName').textContent=fb.name||'غير متاح';$('facebookStatsStatus').textContent=fb.status==='available'?'متاحة':'غير متاحة';$('instagramFollowers').textContent=ig.followers==null?'غير متاح':formatCount(ig.followers);$('instagramMediaCount').textContent=ig.media_count==null?'غير متاح':formatCount(ig.media_count);$('instagramName').textContent=ig.name||'غير متاح'}catch(e){if(!isCurrentAuthEpoch(epoch))return;['facebookFollowers','facebookPageName','facebookStatsStatus','instagramFollowers','instagramMediaCount','instagramName'].forEach(id=>$(id).textContent='غير متاح')}}
const connectionStateLabels={verified:'\u0645\u0631\u062a\u0628\u0637 \u2014 \u062a\u0645 \u0627\u0644\u062a\u062d\u0642\u0642',stale:'\u062d\u0627\u0644\u0629 \u0627\u0644\u0627\u062a\u0635\u0627\u0644 \u063a\u064a\u0631 \u0645\u0624\u0643\u062f\u0629 \u2014 \u0622\u062e\u0631 \u0641\u062d\u0635 \u0623\u0642\u062f\u0645 \u0645\u0646 15 \u062f\u0642\u064a\u0642\u0629 \u0623\u0648 \u063a\u064a\u0631 \u0645\u0633\u062c\u0644\u060c \u0623\u0639\u062f \u0627\u0644\u062a\u062d\u0642\u0642.',needs_reconnect:'\u064a\u062d\u062a\u0627\u062c \u0625\u0639\u0627\u062f\u0629 \u0631\u0628\u0637',permission_missing:'\u0645\u0631\u062a\u0628\u0637 \u2014 \u0635\u0644\u0627\u062d\u064a\u0627\u062a \u0627\u0644\u0642\u0631\u0627\u0621\u0629 \u063a\u064a\u0631 \u0643\u0627\u0641\u064a\u0629.',asset_unavailable:'\u0627\u0644\u062d\u0633\u0627\u0628 \u0627\u0644\u0645\u0631\u062a\u0628\u0637 \u063a\u064a\u0631 \u0645\u062a\u0627\u062d.',temp_error:'\u062a\u0639\u0630\u0651\u0631 \u0627\u0644\u062a\u062d\u0642\u0642 \u0645\u0624\u0642\u062a\u0627\u064b \u2014 \u0623\u0639\u062f \u0627\u0644\u0645\u062d\u0627\u0648\u0644\u0629.',disconnected:'\u063a\u064a\u0631 \u0645\u0631\u062a\u0628\u0637',pending:'\u0642\u064a\u062f \u0627\u0644\u0625\u0639\u062f\u0627\u062f',loading:'جارٍ التحميل…'};
const connectionVerificationTtlMs=900000;
const tokenExpiryWarningMs=10*86400000;
// Days left before a stored, non-refreshable connection token expires; null when there is nothing to warn about.
function tokenExpiryDaysLeft(row){
 if(!row||row.connection_status!=='connected'||row.platform==='youtube')return null;
 const expiry=Date.parse(row.token_expires_at||''),left=expiry-Date.now();
 if(!Number.isFinite(expiry)||left<=60000||left>tokenExpiryWarningMs)return null;
 return Math.max(1,Math.ceil(left/86400000));
}
function daysLabel(days){return days===1?'يوم واحد':days===2?'يومين':formatCount(days)+(days<=10?' أيام':' يوماً')}
function renderAccountNotices(latestByPlatform){
 const host=$('homeAccountsNotice');if(!host)return;const lines=[];
 Object.keys(platformNames).forEach(platform=>{const row=latestByPlatform[platform]||null,state=storedConnectionState(row),days=tokenExpiryDaysLeft(row);
  if(state==='needs_reconnect')lines.push(platformNames[platform]+': انتهى الاتصال — أعد الربط من «الحسابات».');
  else if(days!==null)lines.push(platformNames[platform]+': ينتهي الاتصال خلال '+daysLabel(days)+' — أعد الربط من «الحسابات» قبل ذلك حتى لا يتوقف النشر.');
  else if(state==='permission_missing')lines.push(platformNames[platform]+': صلاحيات القراءة غير كافية — أعد الربط وامنح الصلاحيات المطلوبة.');});
 host.replaceChildren();lines.forEach(text=>{const line=document.createElement('p');line.textContent=text;host.appendChild(line)});host.hidden=lines.length===0;
}
function storedConnectionState(row){
 if(!row)return 'disconnected';
 if(row.connection_status==='revoked')return 'disconnected';
 if(row.connection_status==='reauthorization_required'||['invalid_or_expired_token','missing_access_token','youtube_token_expired_refresh_unsupported'].includes(row.last_error_code))return 'needs_reconnect';
 const expiry=Date.parse(row.token_expires_at||'');
 // YouTube connections are refreshed server-side when a refresh token is available.
 // Do not infer that reauthorization is required from access-token expiry alone.
 const youtubeCanRefresh=row.platform==='youtube'&&row.connection_status==='connected'&&row.last_error_code!=='youtube_token_expired_refresh_unsupported';
 if(Number.isFinite(expiry)&&expiry<=Date.now()+60000&&!youtubeCanRefresh)return 'needs_reconnect';
 const checked=Date.parse(row.last_verified_at||''),fresh=Number.isFinite(checked)&&Date.now()-checked>=0&&Date.now()-checked<connectionVerificationTtlMs;
 if(row.connection_status==='pending')return 'pending';
 if(fresh&&row.last_error_code==='provider_permission_denied')return 'permission_missing';
 if(fresh&&['asset_not_found','asset_id_mismatch','asset_id_missing'].includes(row.last_error_code))return 'asset_unavailable';
 if(row.connection_status==='connected'&&fresh&&!row.last_error_code)return 'verified';
 return 'stale';
}
function connectionMetaText(row,state){
 const name=row?.account_name||row?.external_account_id||'';
 const checked=Date.parse(row?.last_verified_at||'');
 const checkedLabel=Number.isFinite(checked)?'\u0622\u062e\u0631 \u062a\u062d\u0642\u0642: '+new Date(checked).toLocaleString('ar-JO'):'\u0644\u0645 \u064a\u064f\u0633\u062c\u0644 \u0641\u062d\u0635 \u062d\u062f\u064a\u062b';
 const days=tokenExpiryDaysLeft(row),capability=days===null?'':'ينتهي خلال '+daysLabel(days);
 if(state==='verified')return [name,checkedLabel,capability].filter(Boolean).join(' \u00b7 ');
 if(state==='needs_reconnect')return [name,'\u0623\u0639\u062f \u0627\u0644\u0631\u0628\u0637 \u0644\u062a\u062c\u062f\u064a\u062f \u0627\u0644\u0627\u062a\u0635\u0627\u0644',capability].filter(Boolean).join(' \u00b7 ');
 if(state==='permission_missing')return [name,'\u062a\u0639\u0630\u0651\u0631 \u0627\u0644\u0648\u0635\u0648\u0644 \u0628\u0633\u0628\u0628 \u0635\u0644\u0627\u062d\u064a\u0627\u062a \u0627\u0644\u0642\u0631\u0627\u0621\u0629',capability].filter(Boolean).join(' \u00b7 ');
 if(state==='asset_unavailable')return [name,'\u062a\u0639\u0630\u0651\u0631 \u0627\u0644\u0648\u0635\u0648\u0644 \u0625\u0644\u0649 \u0627\u0644\u062d\u0633\u0627\u0628 \u0627\u0644\u0645\u0631\u062a\u0628\u0637',capability].filter(Boolean).join(' \u00b7 ');
 if(state==='stale')return [name,'آخر فحص أقدم من 15 دقيقة أو غير مسجل',checkedLabel,capability].filter(Boolean).join(' \u00b7 ');
 return name||'\u0644\u0627 \u062a\u0648\u062c\u062f \u0628\u064a\u0627\u0646\u0627\u062a \u0627\u062a\u0635\u0627\u0644 \u0628\u0639\u062f';
}
function setPlatformConnectionState(platform,state,metaText){
 const statusEl=$(platform+'Status'),metaEl=$(platform+'Meta');
 if(statusEl){statusEl.textContent=connectionStateLabels[state]||'\u062d\u0627\u0644\u0629 \u063a\u064a\u0631 \u0645\u0639\u0631\u0648\u0641\u0629';statusEl.dataset.state=state;statusEl.classList.toggle('ok',state==='verified')}
 if(metaEl&&metaText!==undefined)metaEl.textContent=metaText;
 document.querySelectorAll('[data-connection-platform="'+platform+'"] .status').forEach(node=>{node.textContent=connectionStateLabels[state]||'\u062d\u0627\u0644\u0629 \u063a\u064a\u0631 \u0645\u0639\u0631\u0648\u0641\u0629';node.dataset.state=state;node.classList.toggle('ok',state==='verified')});
 const suffix=platform[0].toUpperCase()+platform.slice(1),verifyButton=$('verify'+suffix),connectButton=$('connect'+suffix);
 if(verifyButton)verifyButton.disabled=state==='disconnected'||state==='needs_reconnect'||state==='pending'||state==='loading';
 if(connectButton){
  const canReconnect=['needs_reconnect','stale','permission_missing','asset_unavailable','temp_error'].includes(state);
  connectButton.hidden=!(state==='disconnected'||canReconnect);
  if(!connectButton.dataset.defaultLabel)connectButton.dataset.defaultLabel=connectButton.textContent;
  connectButton.textContent=state==='disconnected'?connectButton.dataset.defaultLabel:'إعادة الربط';
 }
 renderHomePlatformStatuses();
}
function applyConnectionVerification(platform,result){
 const state=result.connection_state||'temp_error';
 const checked=Date.parse(result.checked_at||'');
 const parts=[];
 if(result.account_name||result.external_account_id)parts.push(result.account_name||result.external_account_id);
 if(Number.isFinite(checked))parts.push((result.cached?'\u0622\u062e\u0631 \u062a\u062d\u0642\u0642 \u062d\u062f\u064a\u062b: ':'\u062a\u0645 \u0627\u0644\u062a\u062d\u0642\u0642: ')+new Date(checked).toLocaleString('ar-JO'));
 if(result.persisted===false)parts.push('\u062d\u0627\u0644\u0629 \u0627\u0644\u062a\u062d\u0642\u0642 \u0645\u062d\u0641\u0648\u0638\u0629 \u0645\u0624\u0642\u062a\u0627\u064b \u0641\u064a \u0627\u0644\u0630\u0627\u0643\u0631\u0629');
 setPlatformConnectionState(platform,state,parts.join(' \u00b7 ')||connectionStateLabels[state]||'\u062a\u0639\u0630\u0651\u0631 \u0627\u0644\u062a\u062d\u0642\u0642');
}
async function verifyAccountConnection(platform,button){
 const epoch=authSnapshot();
 if(!isCurrentAuthEpoch(epoch)||!button||button.disabled)return;
  const requestId=++verificationRequestSequence;
  button.dataset.verifyRequest=String(requestId);
 button.disabled=true;button.textContent='\u062c\u0627\u0631\u064d \u0627\u0644\u062a\u062d\u0642\u0642\u2026';
 try{
  const {data,error}=await client.auth.getSession();
  if(!isCurrentAuthEpoch(epoch))return;
  if(error)throw error;
  const token=data.session?.access_token;
  if(!token)throw new Error('\u0627\u0646\u062a\u0647\u062a \u062c\u0644\u0633\u0629 \u0627\u0644\u062f\u062e\u0648\u0644. \u0633\u062c\u0651\u0644 \u0627\u0644\u062f\u062e\u0648\u0644 \u0645\u062c\u062f\u062f\u0627\u064b.');
  const response=await fetch('/api/v1/accounts/'+encodeURIComponent(platform)+'/verify',{method:'POST',headers:{Authorization:'Bearer '+token,Accept:'application/json'}});
  const result=await response.json();
  if(!isCurrentAuthEpoch(epoch))return;
  if(!response.ok)throw new Error(result.detail||'\u062a\u0639\u0630\u0651\u0631 \u0627\u0644\u062a\u062d\u0642\u0642 \u0645\u0646 \u0627\u0644\u0627\u062a\u0635\u0627\u0644.');
  applyConnectionVerification(platform,result);
 }catch(error){
  if(!isCurrentAuthEpoch(epoch))return;
  applyConnectionVerification(platform,{connection_state:'temp_error',error_code:'verification_request_failed',publish_capability:'disabled_by_config',persisted:false});
 }finally{
   if(button&&button.dataset.verifyRequest===String(requestId)){button.textContent='تحقق الآن';button.dataset.verifyRequest='';if(!isCurrentAuthEpoch(epoch))button.disabled=true;else{const state=$(platform+'Status')?.dataset.state||'stale';button.disabled=state==='disconnected'||state==='needs_reconnect'||state==='pending'}}
 }
}
// The free hosting tier sleeps when idle; the first request can fail or return 502/503/504 while it wakes.
async function fetchWhileServerWakes(url,options,epoch){
 for(let attempt=0;;attempt++){
  let response=null;
  try{response=await fetch(url,options)}catch(error){if(attempt>=2)throw error}
  if(!isCurrentAuthEpoch(epoch))return null;
  if(response&&![502,503,504].includes(response.status))return response;
  if(attempt>=2)return response;
  Object.keys(platformNames).forEach(platform=>{if($(platform+'Status')?.dataset.state==='loading')setPlatformConnectionState(platform,'loading','جارٍ تشغيل الخادم… قد يستغرق ذلك دقيقة.')});
  await new Promise(resolve=>window.setTimeout(resolve,5000));
  if(!isCurrentAuthEpoch(epoch))return null;
 }
}
async function loadConnections(token){
 const epoch=authSnapshot();
 if(!isCurrentAuthEpoch(epoch))return;
 clearAlert('dataError');
 $('connectionList').innerHTML='<div class="empty">\u062c\u0627\u0631\u064d \u062a\u062d\u0645\u064a\u0644 \u0627\u0644\u0627\u062a\u0635\u0627\u0644\u0627\u062a...</div>';
 Object.keys(platformNames).forEach(platform=>{if(['missing','loading',undefined].includes($(platform+'Status')?.dataset.state))setPlatformConnectionState(platform,'loading','جارٍ تحميل حالة الاتصال…')});
 try{
  if(!token){const {data,error}=await client.auth.getSession();if(error)throw error;if(!isCurrentAuthEpoch(epoch))return;token=data.session?.access_token}
  if(!token)throw new Error('\u0627\u0646\u062a\u0647\u062a \u062c\u0644\u0633\u0629 \u0627\u0644\u062f\u062e\u0648\u0644. \u0633\u062c\u0651\u0644 \u0627\u0644\u062f\u062e\u0648\u0644 \u0645\u062c\u062f\u062f\u0627\u064b.');
  const response=await fetchWhileServerWakes('/api/v1/connections',{headers:{Authorization:'Bearer '+token}},epoch);
  if(!response)return;
  const data=await response.json();
  if(!isCurrentAuthEpoch(epoch))return;
  if(!response.ok)throw new Error(response.status===403?'\u0647\u0630\u0627 \u0627\u0644\u062d\u0633\u0627\u0628 \u063a\u064a\u0631 \u0645\u062e\u0648\u0651\u0644 \u0628\u0627\u0644\u062f\u062e\u0648\u0644 \u0625\u0644\u0649 HT STUDIO.':data.detail||'\u062a\u0639\u0630\u0631 \u062a\u062d\u0645\u064a\u0644 \u0627\u0644\u0627\u062a\u0635\u0627\u0644\u0627\u062a.');
  const allRows=Array.isArray(data.connections)?data.connections:[];
  const latestByPlatform={};
  allRows.forEach(row=>{if(!latestByPlatform[row.platform])latestByPlatform[row.platform]=row});
  const rows=allRows.filter(row=>row.connection_status==='connected');
  for(const platform of Object.keys(platformNames)){
   const row=latestByPlatform[platform]||null;
   const state=storedConnectionState(row);
   setPlatformConnectionState(platform,state,connectionMetaText(row,state));
   const verifyButton=$('verify'+platform[0].toUpperCase()+platform.slice(1));
   if(verifyButton)verifyButton.disabled=!(row&&['connected','error'].includes(row.connection_status)&&!['needs_reconnect','disconnected','pending'].includes(state));
  }
  renderAccountNotices(latestByPlatform);
  if(!allRows.length){
   $('connectionList').innerHTML='<div class="empty">\u0644\u0627 \u062a\u0648\u062c\u062f \u0627\u062a\u0635\u0627\u0644\u0627\u062a \u0645\u0633\u062c\u0644\u0629.</div>';
  }else{
   $('connectionList').innerHTML=allRows.map(row=>{
    const state=storedConnectionState(row),canDisconnect=['connected','reauthorization_required','error'].includes(row.connection_status);
    return '<div class="connection" data-connection-platform="'+escapeHtml(row.platform)+'"><div><strong>'+escapeHtml(platformNames[row.platform]||row.platform)+'</strong><div class="muted">'+escapeHtml(row.account_name||row.external_account_id||'\u062d\u0633\u0627\u0628')+'</div></div><div class="connection-actions"><span class="status" data-state="'+escapeHtml(state)+'">'+escapeHtml(connectionStateLabels[state]||'\u062d\u0627\u0644\u0629 \u063a\u064a\u0631 \u0645\u0639\u0631\u0648\u0641\u0629')+'</span>'+(canDisconnect?'<button class="danger" data-disconnect="'+escapeHtml(row.id)+'">\u0625\u0644\u063a\u0627\u0621 \u0627\u0644\u0631\u0628\u0637</button>':'')+'</div></div>';
   }).join('');
   $('connectionList').querySelectorAll('[data-disconnect]').forEach(button=>button.addEventListener('click',()=>disconnectConnection(button.dataset.disconnect,button)));
  }
  const readableRows=rows.filter(row=>{
   const state=storedConnectionState(row);
   return !['permission_missing','asset_unavailable','needs_reconnect'].includes(state);
  });
  // The content library is fetched when it is opened; refresh it here only if it is on screen.
  const libraryOpen=$('contentLibrary')&&!$('contentLibrary').classList.contains('hidden');
  if(contentLoadState!=='loading')contentLoadState='idle';
  await Promise.all([
   readableRows.some(row=>row.platform==='youtube')?loadYoutubeStats(token):Promise.resolve(),
   readableRows.some(row=>row.platform==='facebook'||row.platform==='instagram')?loadPlatformStats(token):Promise.resolve(),
   libraryOpen&&contentLoadState==='idle'?loadContent(token):Promise.resolve()
  ]);
 }catch(error){
  if(!isCurrentAuthEpoch(epoch))return;
  $('connectionList').innerHTML='<div class="empty">\u0644\u0645 \u0646\u062a\u0645\u0643\u0646 \u0645\u0646 \u062c\u0644\u0628 \u0627\u0644\u0627\u062a\u0635\u0627\u0644\u0627\u062a.</div>';
  ['youtube','facebook','instagram'].forEach(platform=>setPlatformConnectionState(platform,'temp_error','\u062a\u0639\u0630\u0651\u0631 \u062a\u062d\u0645\u064a\u0644 \u062d\u0627\u0644\u0629 \u0627\u0644\u0627\u062a\u0635\u0627\u0644.'));
  alertBox('dataError',error.message||'\u062a\u0639\u0630\u0631 \u062a\u062d\u0645\u064a\u0644 \u0627\u0644\u0628\u064a\u0627\u0646\u0627\u062a.');
 }
}
async function disconnectConnection(id,button){if(!(await window.htConfirm('هل تريد إلغاء ربط هذا الحساب من HT STUDIO؟',{title:'إلغاء ربط الحساب',confirmText:'إلغاء الربط',cancelText:'إبقاء الحساب',danger:true})))return;const epoch=authSnapshot();button.disabled=true;try{const {data,error}=await client.auth.getSession();if(!isCurrentAuthEpoch(epoch))return;if(error)throw error;if(!data.session?.access_token)throw new Error('انتهت جلسة الدخول. سجّل الدخول مجدداً.');const r=await fetch('/api/v1/connections/'+encodeURIComponent(id),{method:'DELETE',headers:{Authorization:'Bearer '+data.session.access_token}});const result=await r.json();if(!isCurrentAuthEpoch(epoch))return;if(!r.ok)throw new Error(result.detail||'تعذر إلغاء الربط');await loadConnections(data.session.access_token)}catch(e){if(!isCurrentAuthEpoch(epoch))return;alertBox('dataError','تعذر إلغاء الربط: '+(e.message||'تحقق من الاتصال ثم أعد المحاولة.'))}finally{if(isCurrentAuthEpoch(epoch))button.disabled=false}}
function pauseOtherPlayers(active){document.querySelectorAll('.content-item video').forEach(v=>{if(v!==active)v.pause()});document.querySelectorAll('.content-item iframe').forEach(frame=>{if(frame!==active){try{frame.contentWindow.postMessage(JSON.stringify({event:'command',func:'pauseVideo',args:[]}), '*')}catch(_){}}})}
function initializeYoutubePlayers(){if(!window.YT||!window.YT.Player){if(!window.__htYtApiLoading){window.__htYtApiLoading=true;window.onYouTubeIframeAPIReady=initializeYoutubePlayers;const tag=document.createElement('script');tag.src='https://www.youtube.com/iframe_api';document.head.appendChild(tag)}return}document.querySelectorAll('.content-item iframe[src*="youtube-nocookie.com/embed/"]').forEach(frame=>{if(frame.dataset.htPlayer)return;frame.dataset.htPlayer='1';new YT.Player(frame,{events:{onStateChange:event=>{if(event.data===1)pauseOtherPlayers(frame)}}})})}
function setProfileImage(platform,url){if(!url||typeof url!=='string'||!url.startsWith('https://'))return;profileImages[platform]=url;const img=$(platform+'Avatar');if(img){img.src=url;img.style.display='block'}}
function escapeHtml(v){return String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]))}
async function startOAuth(platform,buttonId){clearAlert('dataError');const epoch=authSnapshot(),button=$(buttonId);button.disabled=true;try{const {data,error}=await client.auth.getSession();if(!isCurrentAuthEpoch(epoch))return;if(error)throw error;if(!data.session?.access_token)throw new Error('انتهت جلسة الدخول. سجّل الدخول مجدداً.');const response=await fetch('/api/v1/oauth/'+platform+'/start',{method:'POST',headers:{Authorization:'Bearer '+data.session.access_token}});const payload=await response.json();if(!isCurrentAuthEpoch(epoch))return;if(!response.ok)throw new Error(payload.detail||'تعذر بدء الربط.');if(!payload.authorization_url)throw new Error('لم يُرجع مزود الخدمة رابط التفويض.');window.location.assign(payload.authorization_url)}catch(e){if(!isCurrentAuthEpoch(epoch))return;alertBox('dataError','تعذر بدء الربط: '+(e.message||'تحقق من إعدادات الاتصال ثم أعد المحاولة.'))}finally{if(isCurrentAuthEpoch(epoch))button.disabled=false}}
async function logout(){authEpoch++;window.HTStudioRuntimeHealth?.stop();clearRecoveryMarker();activeSession=null;setAuthState('unauthenticated');clearSensitiveSessionUi();window.HTStudioComposer?.setUser(null,null,null);window.HTStudioWorkflow?.setUser(null);showAuthView();try{const {error}=await client.auth.signOut({scope:'local'});if(error)throw error}catch(_){alertBox('loginError','تم تسجيل الخروج من هذا المتصفح محلياً. تعذر تأكيد إبطال رمز التحديث على الخادم؛ أعد المحاولة عند توفر الاتصال.')}}
if($('contentSearch'))$('contentSearch').addEventListener('input',e=>{contentState.search=e.target.value.trim();contentState.page=1;renderContent()});if($('contentTypeFilter'))$('contentTypeFilter').addEventListener('change',e=>{contentState.type=e.target.value;contentState.page=1;renderContent()});if($('contentSort'))$('contentSort').addEventListener('change',e=>{contentState.sort=e.target.value;contentState.page=1;renderContent()});
const backToTop=$('backToTop'),siteFooter=$('contact');
function syncBackToTopFooterOffset(){if(!backToTop||!siteFooter)return;const rect=siteFooter.getBoundingClientRect(),height=window.innerHeight,visibleHeight=Math.max(0,Math.min(height,rect.bottom)-Math.max(0,rect.top)),footerOffset=Math.max(0,height-Math.max(0,rect.top));if(visibleHeight>0){backToTop.style.setProperty('--footer-visible-height',footerOffset+'px');backToTop.classList.add('near-footer');backToTop.classList.toggle('near-footer-hidden',rect.top<70)}else{backToTop.classList.remove('near-footer','near-footer-hidden');backToTop.style.removeProperty('--footer-visible-height')}}
backToTop.addEventListener('click',()=>window.scrollTo({top:0,behavior:'smooth'}));
window.addEventListener('scroll',()=>{backToTop.classList.toggle('visible',window.scrollY>350);syncBackToTopFooterOffset()},{passive:true});
window.addEventListener('resize',syncBackToTopFooterOffset);
if(siteFooter&&window.IntersectionObserver){const footerObserver=new window.IntersectionObserver(syncBackToTopFooterOffset,{threshold:0});footerObserver.observe(siteFooter)}
syncBackToTopFooterOffset();$('loginBtn').addEventListener('click',login);
const passwordToggle=$('passwordToggle');
if(passwordToggle)passwordToggle.addEventListener('click',()=>{const field=$('password'),show=field.type==='password';field.type=show?'text':'password';passwordToggle.setAttribute('aria-pressed',String(show));passwordToggle.textContent=show?'إخفاء':'إظهار'});
$('forgotPassword').addEventListener('click',async()=>{clearAlert('loginError');const email=$('email').value.trim();if(!email){alertBox('loginError','أدخل بريدك الإلكتروني أولاً لاستلام رابط الاستعادة.');$('email').focus();return}if(!/^[^\s@]+@[^\s@]+\.[^\s@]{2,}$/.test(email)){alertBox('loginError','أدخل بريداً إلكترونياً صحيحاً أولاً.');$('email').focus();return}const now=Date.now();if(now<resetCooldownUntil){alertBox('loginError','يرجى الانتظار قبل طلب رابط استعادة جديد.');return}const button=$('forgotPassword');button.disabled=true;resetCooldownUntil=now+60000;try{await client.auth.resetPasswordForEmail(email,{redirectTo:window.location.origin+'/'});alertBox('loginError','إذا كان البريد مسجلاً، فستصلك رسالة تتضمن رابط استعادة كلمة المرور.')}catch(_){alertBox('loginError','إذا كان البريد مسجلاً، فستصلك رسالة تتضمن رابط استعادة كلمة المرور.')}finally{window.setTimeout(()=>{if(Date.now()>=resetCooldownUntil)button.disabled=false},60000)}});
$('saveNewPassword').addEventListener('click',async()=>{const password=$('newPassword').value;if(password.length<8){$('recoveryMessage').textContent='استخدم كلمة مرور من 8 أحرف على الأقل.';return}const button=$('saveNewPassword'),epoch=authSnapshot();let passwordUpdated=false;button.disabled=true;try{const {error}=await client.auth.updateUser({password});if(epoch!==authEpoch)return;if(error)throw error;passwordUpdated=true;clearRecoveryMarker();$('recoveryMessage').textContent='تم تحديث كلمة المرور بنجاح.';const {data,error:sessionError}=await client.auth.getSession();if(epoch!==authEpoch)return;if(sessionError)throw sessionError;if(data.session)showDashboard(data.session);else{setAuthState('unauthenticated');showAuthView();alertBox('loginError','تم تحديث كلمة المرور بنجاح. سجّل الدخول باستخدام كلمة المرور الجديدة.')}}catch(e){if(epoch===authEpoch)$('recoveryMessage').textContent=passwordUpdated?'تم تحديث كلمة المرور بنجاح. سجّل الدخول مجدداً.':'تعذر تحديث كلمة المرور. أعد فتح رابط الاستعادة وحاول مجدداً.'}finally{if(epoch===authEpoch)button.disabled=false}});
client.auth.onAuthStateChange((event,session)=>{if(event==='PASSWORD_RECOVERY'){authEpoch++;window.HTStudioRuntimeHealth?.stop();recoveryGuard=true;if(persistRecoveryMarker())clearRecoveryUrlAfterSdkCapture();activeSession=null;setAuthState('recovery');document.body.classList.remove('authenticated');$('dashboard').classList.add('hidden');$('authRecovery').classList.remove('hidden');$('authLoginMount').classList.add('hidden');window.HTStudioComposer?.setUser(null,null,null);window.HTStudioWorkflow?.setUser(null);clearSensitiveSessionUi();return}if(event==='SIGNED_OUT'){authEpoch++;window.HTStudioRuntimeHealth?.stop();clearRecoveryMarker();activeSession=null;setAuthState('unauthenticated');window.HTStudioComposer?.setUser(null,null,null);window.HTStudioWorkflow?.setUser(null);clearSensitiveSessionUi();showAuthView();return}if(event==='TOKEN_REFRESHED'&&session&&!recoveryGuard){activeSession=session;window.HTStudioComposer?.updateAccessToken?.(session.access_token);return}if((event==='INITIAL_SESSION'||event==='SIGNED_IN'||event==='USER_UPDATED')&&session){if(recoveryGuard){setAuthState('recovery');$('authRecovery').classList.remove('hidden');$('authLoginMount').classList.add('hidden');document.body.classList.remove('authenticated');$('dashboard').classList.add('hidden');return}showDashboard(session)}else if(event==='INITIAL_SESSION'&&!session&&!recoveryGuard){setAuthState('unauthenticated');showAuthView()}});
const authSlides=[...document.querySelectorAll('[data-auth-slide]')],authDots=[...document.querySelectorAll('[data-auth-go]')],authPrev=document.querySelector('[data-auth-prev]'),authNext=document.querySelector('[data-auth-next]'),authShowcase=document.querySelector('.auth-showcase'),authReducedMotion=window.matchMedia('(prefers-reduced-motion: reduce)');let authSlideIndex=0,authSlideTimer=null,authCarouselPaused=false;
function setAuthSlide(target){const nextIndex=typeof target==='number'?((target%authSlides.length)+authSlides.length)%authSlides.length:authSlides.findIndex(slide=>slide.dataset.authSlide===target);if(nextIndex<0||!authSlides.length)return;authSlides.forEach((slide,index)=>{const active=index===nextIndex;slide.classList.toggle('active',active);slide.setAttribute('aria-hidden',String(!active))});authDots.forEach((dot,index)=>{const active=index===nextIndex;dot.classList.toggle('active',active);dot.setAttribute('aria-current',active?'true':'false');dot.setAttribute('aria-pressed',String(active))});authSlideIndex=nextIndex}
function stopAuthSlideTimer(){if(authSlideTimer!==null){window.clearInterval(authSlideTimer);authSlideTimer=null}}
function startAuthSlideTimer(){stopAuthSlideTimer();if(authSlides.length<2||authCarouselPaused||authReducedMotion.matches||document.body.classList.contains('authenticated'))return;authSlideTimer=window.setInterval(()=>{if(document.body.classList.contains('authenticated')){stopAuthSlideTimer();return}setAuthSlide(authSlideIndex+1)},5000)}
function pauseAuthCarousel(){authCarouselPaused=true;stopAuthSlideTimer()}
function resumeAuthCarousel(){authCarouselPaused=false;startAuthSlideTimer()}
setAuthSlide(0);
authDots.forEach((dot,index)=>dot.addEventListener('click',()=>{setAuthSlide(index);startAuthSlideTimer()}));
authPrev?.addEventListener('click',()=>{setAuthSlide(authSlideIndex-1);startAuthSlideTimer()});
authNext?.addEventListener('click',()=>{setAuthSlide(authSlideIndex+1);startAuthSlideTimer()});
authShowcase?.addEventListener('mouseenter',pauseAuthCarousel);
authShowcase?.addEventListener('mouseleave',resumeAuthCarousel);
authShowcase?.addEventListener('focusin',pauseAuthCarousel);
authShowcase?.addEventListener('focusout',event=>{if(!authShowcase.contains(event.relatedTarget))resumeAuthCarousel()});
if(typeof authReducedMotion.addEventListener==='function')authReducedMotion.addEventListener('change',()=>{if(authReducedMotion.matches)stopAuthSlideTimer();else startAuthSlideTimer()});
const AuthMutationObserver=window.MutationObserver||window.WebKitMutationObserver;if(AuthMutationObserver){const authStateObserver=new AuthMutationObserver(()=>{if(document.body.classList.contains('authenticated'))stopAuthSlideTimer();else startAuthSlideTimer()});authStateObserver.observe(document.body,{attributes:true,attributeFilter:['class']})}
startAuthSlideTimer();
$('password').addEventListener('keydown',e=>{if(e.key==='Enter')login()});$('refreshBtn').addEventListener('click',()=>loadConnections());$('logoutBtn').addEventListener('click',logout);$('logoutSidebarBtn').addEventListener('click',logout);$('connectYoutube').addEventListener('click',()=>startOAuth('youtube','connectYoutube'));$('connectFacebook').addEventListener('click',()=>startOAuth('facebook','connectFacebook'));$('connectInstagram').addEventListener('click',()=>startOAuth('instagram','connectInstagram'));
[['youtube','verifyYoutube'],['facebook','verifyFacebook'],['instagram','verifyInstagram']].forEach(([platform,id])=>$(id)?.addEventListener('click',()=>verifyAccountConnection(platform,$(id))));
(function showOAuthResult(){const result=new URLSearchParams(window.location.search).get('oauth');if(!result)return;const messages={success:'تم التحقق من الحساب وحفظ الاتصال بنجاح.',cancelled:'تم إلغاء عملية الربط.',invalid_state:'انتهت صلاحية طلب الربط أو استُخدم مسبقاً. أعد المحاولة.',no_assets:'تم التفويض، لكن لم يعثر المزود على قناة أو صفحة متاحة لهذا الحساب.',no_instagram:'لم يُعثر على حساب Instagram احترافي مرتبط بصفحاتك. تحقق من ربط Instagram بصفحة Facebook ومن الصلاحيات.',missing_permissions:'لم يمنح تطبيق Meta جميع صلاحيات القراءة المطلوبة. راجع صلاحيات pages_show_list وpages_read_engagement وinstagram_basic ثم أعد الربط.',unsupported:'منصة الربط غير مدعومة.',access_denied:'هذا الحساب غير مخوّل بإكمال ربط المنصة.',server_error:'تعذر إكمال الربط. تحقق من إعدادات OAuth ومفتاح التشفير في الخادم.'};history.replaceState({},'',window.location.pathname);alertBox('dataError',messages[result]||'تعذر إكمال الربط.');})();
(async()=>{try{const {data,error}=await client.auth.getSession();if(error)throw error;if(recoveryGuard){setAuthState('recovery');$('authRecovery').classList.remove('hidden');$('authLoginMount').classList.add('hidden');document.body.classList.remove('authenticated');$('dashboard').classList.add('hidden');return}if(data.session)showDashboard(data.session);else{setAuthState('unauthenticated');showAuthView()}}catch(e){if(recoveryGuard){setAuthState('recovery');$('authRecovery').classList.remove('hidden');$('authLoginMount').classList.add('hidden')}else{setAuthState('unauthenticated');alertBox('loginError','تعذر استعادة جلسة الدخول. سجّل الدخول مجدداً.')}}})();



initializeWorkspaceNavigation();window.HTStudioComposer?.init();window.HTStudioWorkflow?.init();
let copyToastTimer=null;
function showCopyToast(message){const toast=$('copyToast');if(!toast)return;toast.textContent=message;if(copyToastTimer!==null)window.clearTimeout(copyToastTimer);copyToastTimer=window.setTimeout(()=>{toast.textContent='';copyToastTimer=null},2400)}
function copyContactNumber(value,button){
 const showCopied=()=>{showCopyToast('تم نسخ الرقم '+value);if(button){const old=button.textContent;button.textContent='تم النسخ ✓';window.setTimeout(()=>button.textContent=old,1500)}};
 const fallback=()=>{const field=document.createElement('textarea');field.value=value;field.setAttribute('readonly','');field.style.position='fixed';field.style.opacity='0';document.body.appendChild(field);field.select();let ok=false;try{ok=document.execCommand('copy')}catch(_){}field.remove();if(ok)showCopied();else showCopyToast('تعذر النسخ تلقائياً؛ يمكنك تحديد الرقم ونسخه يدوياً.')};
 if(navigator.clipboard&&window.isSecureContext){navigator.clipboard.writeText(value).then(showCopied).catch(fallback)}else fallback();
}
document.querySelectorAll('[data-copy]').forEach(button=>button.addEventListener('click',()=>copyContactNumber(button.dataset.copy,button)));
window.addEventListener('load',()=>{const screen=$('openingScreen');if(screen)setTimeout(()=>screen.remove(),3400)},{once:true});

})();
