/* global HTStudioDrafts, HTStudioPayload */
(()=>{'use strict';
const PREFIX='ht_studio_workflow_v1:',PREFLIGHT_TTL_MS=15*60*1000;let ownerId=null,storageWarning=null,remoteState={schedules:[],publish_jobs:[]};const inFlightDryRuns=new Set();let monthCursor=new Date(new Date().getFullYear(),new Date().getMonth(),1);
const $=id=>document.getElementById(id);
const DEFAULT_AUTOMATION_SCHEDULES=[
 {target_key:'facebook_news_generate',slots:['07:00','19:00']},
 {target_key:'facebook_news_publish',slots:['09:00','16:00','20:00','00:00']},
 {target_key:'instagram_reels_generate',slots:['07:00']},
 {target_key:'instagram_reels_publish',slots:['09:00','15:00','21:00']}
];
function emptyState(){return {preflights:Object.create(null),approvals:[],events:[],schedules:[],publish_jobs:[]}}
function key(){return ownerId?PREFIX+ownerId:null}
function read(){const k=key();if(!k)return emptyState();try{const raw=JSON.parse(localStorage.getItem(k)||'null');storageWarning=null;if(!raw||typeof raw!=='object'||Array.isArray(raw))return emptyState();const validStatuses=['pending','approved','rejected','dry_run_completed','completed','cancelled','superseded','preflight_blocked'];const approvals=Array.isArray(raw.approvals)?raw.approvals.filter(row=>row&&typeof row==='object'&&!Array.isArray(row)&&typeof row.id==='string'&&typeof row.draft_id==='string'&&validStatuses.includes(row.status)):[];const events=Array.isArray(raw.events)?raw.events.filter(entry=>entry&&typeof entry==='object'&&!Array.isArray(entry)&&typeof entry.created_at==='string'&&typeof entry.message==='string'):[];const preflights=Object.create(null);if(raw.preflights&&typeof raw.preflights==='object'&&!Array.isArray(raw.preflights)){Object.entries(raw.preflights).forEach(([draftId,record])=>{if(!['__proto__','constructor','prototype'].includes(draftId)&&record&&typeof record==='object'&&!Array.isArray(record))preflights[draftId]=record})}return {preflights,approvals,events,schedules:Array.isArray(raw.schedules)?raw.schedules:[],publish_jobs:Array.isArray(raw.publish_jobs)?raw.publish_jobs:[]}}catch(_){storageWarning='تعذر قراءة بيانات سير العمل المحلية؛ قد تكون البيانات تالفة أو أن المتصفح يمنع التخزين.';return emptyState()}}function write(state){const k=key();if(!k)throw new Error('يلزم تسجيل الدخول لإدارة سير العمل المحلي.');try{localStorage.setItem(k,JSON.stringify(state));storageWarning=null}catch(error){storageWarning=error&&(['QuotaExceededError','NS_ERROR_DOM_QUOTA_REACHED'].includes(error.name)||error.code===22||error.code===1014)?'مساحة التخزين المحلية ممتلئة؛ صدّر المسودات أو احذف بيانات قديمة.':'تعذر حفظ حالة سير العمل محلياً؛ تحقق من إعدادات التخزين في المتصفح.';throw new Error(storageWarning)}}function id(){return window.crypto&&crypto.randomUUID?crypto.randomUUID():'wf-'+Date.now()+'-'+Math.random().toString(16).slice(2)}function event(state,type,record,message){state.events.unshift({id:id(),type,record_id:record?.id||record?.draft_id||null,title:record?.title||'',message,created_at:new Date().toISOString()});state.events=state.events.slice(0,500)}
function draftById(draftId){return HTStudioDrafts.list().find(row=>row.id===draftId)||null}
function scheduleFuture(draft){const when=Date.parse(draft?.payload?.scheduled_for||'');return Number.isFinite(when)&&when>Date.now()}
function preflightReady(record,draft){const checked=Date.parse(record?.checked_at||''),age=Date.now()-checked,localFingerprint=HTStudioPayload.fingerprint(draft?.payload,draft?.asset_url),serverFingerprint=draft?.payload_fingerprint;return !!(record&&draft&&record.draft_payload_fingerprint_local===localFingerprint&&(!serverFingerprint||record.draft_payload_fingerprint===serverFingerprint)&&record.ready===true&&Number.isFinite(checked)&&age>=0&&age<=PREFLIGHT_TTL_MS)}
function recordPreflight(draftId,report,draftUpdatedAt){
 if(!ownerId||!draftId||!report)return false;const draft=draftById(draftId);if(!draft||draft.updated_at!==draftUpdatedAt)return false;
 const state=read(),results=Array.isArray(report.results)?report.results:[],statuses=results.map(item=>item.status),checkedAt=new Date().toISOString(),localFingerprint=HTStudioPayload.fingerprint(draft.payload,draft.asset_url),serverFingerprint=report.payload_fingerprint||draft.payload_fingerprint||null,missingPermissions=results.flatMap(item=>item.missing_permissions||[]),blockingChecks=results.flatMap(item=>(item.checks||[]).filter(check=>check.severity==='error'&&check.code!=='publish_permission_missing').map(check=>check.code)),ready=report.overall_status==='ready_for_dry_run'&&results.length>0&&results.every(item=>item.simulation_ready===true),livePublishReady=results.length>0&&results.every(item=>item.status==='ready_for_dry_run');
 state.preflights[draftId]={draft_updated_at:draftUpdatedAt,draft_payload_fingerprint:serverFingerprint,draft_payload_fingerprint_local:localFingerprint,checked_at:checkedAt,idempotency_key:report.idempotency_key||null,missing_permissions:missingPermissions,blocking_checks:blockingChecks,live_publish_ready:livePublishReady,statuses,ready};
 event(state,'preflight',draft,ready?'\u0627\u062c\u062a\u0627\u0632\u062a \u0627\u0644\u0645\u0633\u0648\u062f\u0629 \u0641\u062d\u0648\u0635 \u0627\u0644\u0645\u062d\u0627\u0643\u0627\u0629 \u0644\u062c\u0645\u064a\u0639 \u0627\u0644\u0645\u0646\u0635\u0627\u062a.':'\u0627\u0644\u0645\u062d\u0627\u0643\u0627\u0629 \u0645\u062d\u062c\u0648\u0628\u0629 \u0628\u0633\u0628\u0628 \u0641\u062d\u0648\u0635 \u0627\u0644\u0645\u062d\u062a\u0648\u0649 \u0623\u0648 \u0627\u0644\u0627\u062a\u0635\u0627\u0644.');write(state);render();return ready
}
async function requestApproval(draftId){
 const draft=draftById(draftId);if(!draft)throw new Error('\u0627\u0644\u0645\u0633\u0648\u062f\u0629 \u063a\u064a\u0631 \u0645\u0648\u062c\u0648\u062f\u0629.');if(draft.persistence_mode!=='supabase')throw new Error('\u0627\u062d\u0641\u0638 \u0627\u0644\u0645\u0633\u0648\u062f\u0629 \u0639\u0644\u0649 \u0627\u0644\u062e\u0627\u062f\u0645 \u0623\u0648\u0644\u0627\u064b \u0642\u0628\u0644 \u0637\u0644\u0628 \u0627\u0644\u0645\u0648\u0627\u0641\u0642\u0629.');if(!scheduleFuture(draft))throw new Error('\u0645\u0648\u0639\u062f \u0627\u0644\u062c\u062f\u0648\u0644\u0629 \u064a\u062c\u0628 \u0623\u0646 \u064a\u0643\u0648\u0646 \u0641\u064a \u0627\u0644\u0645\u0633\u062a\u0642\u0628\u0644.');
 const state=read(),preflight=state.preflights[draftId],localFingerprint=HTStudioPayload.fingerprint(draft.payload,draft.asset_url),serverFingerprint=draft.payload_fingerprint;if(!preflightReady(preflight,draft))throw new Error('\u064a\u062c\u0628 \u0627\u062c\u062a\u064a\u0627\u0632 \u0641\u062d\u0635 \u062c\u0627\u0647\u0632\u064a\u0629 \u0627\u0644\u0645\u0646\u0634\u0648\u0631 \u0639\u0644\u0649 \u0627\u0644\u0646\u0633\u062e\u0629 \u0627\u0644\u0645\u062d\u0641\u0648\u0638\u0629 \u062e\u0644\u0627\u0644 \u0622\u062e\u0631 15 \u062f\u0642\u064a\u0642\u0629.');
 if(state.approvals.some(row=>row.draft_id===draftId&&row.draft_payload_fingerprint===serverFingerprint&&['pending','approved','dry_run_completed','completed'].includes(row.status)))throw new Error('\u064a\u0648\u062c\u062f \u0628\u0627\u0644\u0641\u0639\u0644 \u0637\u0644\u0628 \u0646\u0634\u0637 \u0623\u0648 \u0645\u062d\u0627\u0643\u0627\u0629 \u0645\u0643\u062a\u0645\u0644\u0629 \u0644\u0647\u0630\u0647 \u0627\u0644\u0646\u0633\u062e\u0629\u061b \u0644\u0646 \u064a\u062a\u0645 \u0625\u0646\u0634\u0627\u0621 \u0637\u0644\u0628 \u0645\u0643\u0631\u0631.');
 const ownerAtStart=ownerId,api=window.HTStudioComposer?.requestApi;if(typeof api!=='function')throw new Error('\u0627\u062a\u0635\u0627\u0644 \u0627\u0644\u062e\u0627\u062f\u0645 \u063a\u064a\u0631 \u0645\u062a\u0627\u062d.');
 let response;try{response=await api('/api/v1/studio/drafts/'+encodeURIComponent(draftId)+'/approval',{method:'POST'})}catch(error){void loadRemoteWorkflow();throw error}if(ownerId!==ownerAtStart)throw new Error('\u062a\u063a\u064a\u0631 \u0627\u0644\u062d\u0633\u0627\u0628 \u0623\u062b\u0646\u0627\u0621 \u0637\u0644\u0628 \u0627\u0644\u0645\u0648\u0627\u0641\u0642\u0629\u061b \u062a\u0645 \u062a\u062c\u0627\u0647\u0644 \u0627\u0644\u0646\u062a\u064a\u062c\u0629.');
 const approval=response.approval;if(!approval?.id)throw new Error('\u0644\u0645 \u064a\u064f\u0631\u062c\u0639 \u0627\u0644\u062e\u0627\u062f\u0645 \u0637\u0644\u0628 \u0645\u0648\u0627\u0641\u0642\u0629 \u0635\u0627\u0644\u062d\u0627\u064b.');
 const record={id:approval.id,draft_id:draftId,draft_updated_at:draft.updated_at,draft_payload_fingerprint:approval.payload_fingerprint||serverFingerprint,draft_payload_fingerprint_local:localFingerprint,preflight_checked_at:approval.preflight_checked_at,title:draft.title||'\u0645\u0633\u0648\u062f\u0629 \u0628\u062f\u0648\u0646 \u0639\u0646\u0648\u0627\u0646',scheduled_for:approval.scheduled_for||draft.payload.scheduled_for,target_platforms:approval.target_platforms||[...draft.payload.target_platforms],preflight_idempotency_key:approval.preflight_idempotency_key||preflight.idempotency_key,idempotency_key:approval.idempotency_key,status:approval.status,created_at:approval.created_at,approved_at:approval.approved_at,completed_at:approval.completed_at};
 const latest=read();latest.approvals=latest.approvals.filter(row=>row.id!==record.id);latest.approvals.forEach(row=>{if(row.draft_id===draftId&&['pending','approved'].includes(row.status)&&row.draft_payload_fingerprint!==record.draft_payload_fingerprint){row.status='superseded';row.completed_at=new Date().toISOString()}});latest.approvals.unshift(record);latest.approvals=latest.approvals.slice(0,500);
 const fresh=latest.preflights[draftId];if(fresh){fresh.checked_at=approval.preflight_checked_at;fresh.draft_payload_fingerprint=approval.payload_fingerprint;fresh.draft_payload_fingerprint_local=localFingerprint;fresh.idempotency_key=approval.idempotency_key}
 event(latest,'approval_requested',record,'\u062a\u0645 \u062d\u0641\u0638 \u0637\u0644\u0628 \u0627\u0644\u0645\u0648\u0627\u0641\u0642\u0629 \u0639\u0644\u0649 \u0627\u0644\u062e\u0627\u062f\u0645 \u0644\u0644\u0646\u0633\u062e\u0629 \u0627\u0644\u0645\u062d\u062f\u062f\u0629.');write(latest);render();void loadRemoteWorkflow();return record
}
function removeDraft(draftId){const state=read();delete state.preflights[draftId];state.approvals.forEach(record=>{if(record.draft_id===draftId&&['pending','approved'].includes(record.status)){record.status='cancelled';record.completed_at=new Date().toISOString();event(state,'cancelled',record,'أُلغيت الموافقة المحلية لأن المسودة حُذفت.')}});write(state);render()}async function approve(approvalId){const state=read(),record=state.approvals.find(row=>row.id===approvalId);if(!record||record.status!=='pending')throw new Error('\u0637\u0644\u0628 \u0627\u0644\u0645\u0648\u0627\u0641\u0642\u0629 \u063a\u064a\u0631 \u0645\u0648\u062c\u0648\u062f \u0623\u0648 \u0644\u0645 \u064a\u0639\u062f \u0628\u0627\u0646\u062a\u0638\u0627\u0631 \u0627\u0644\u0645\u0648\u0627\u0641\u0642\u0629.');const draft=draftById(record.draft_id);if(!draft||draft.persistence_mode!=='supabase'||draft.payload_fingerprint!==record.draft_payload_fingerprint||HTStudioPayload.fingerprint(draft.payload,draft.asset_url)!==record.draft_payload_fingerprint_local||!scheduleFuture(draft))throw new Error('\u0627\u0644\u0645\u0633\u0648\u062f\u0629 \u062a\u063a\u064a\u0631\u062a \u0623\u0648 \u0645\u0648\u0639\u062f\u0647\u0627 \u0627\u0646\u062a\u0647\u0649\u061b \u0627\u062d\u0641\u0638 \u0646\u0633\u062e\u0629 \u062c\u062f\u064a\u062f\u0629 \u0648\u0627\u0637\u0644\u0628 \u0627\u0644\u0645\u0648\u0627\u0641\u0642\u0629 \u0645\u062c\u062f\u062f\u0627\u064b.');const ownerAtStart=ownerId,localFingerprint=HTStudioPayload.fingerprint(draft.payload,draft.asset_url),api=window.HTStudioComposer?.requestApi;if(typeof api!=='function')throw new Error('\u0627\u062a\u0635\u0627\u0644 \u0627\u0644\u062e\u0627\u062f\u0645 \u063a\u064a\u0631 \u0645\u062a\u0627\u062d.');let result;try{result=await api('/api/v1/studio/approvals/'+encodeURIComponent(approvalId)+'/decision',{method:'POST',body:JSON.stringify({decision:'approved'})})}catch(error){void loadRemoteWorkflow();throw error}if(ownerId!==ownerAtStart)throw new Error('\u062a\u063a\u064a\u0631 \u0627\u0644\u062d\u0633\u0627\u0628 \u0623\u062b\u0646\u0627\u0621 \u0627\u0644\u0627\u0639\u062a\u0645\u0627\u062f\u061b \u062a\u0645 \u062a\u062c\u0627\u0647\u0644 \u0627\u0644\u0646\u062a\u064a\u062c\u0629.');const latestDraft=draftById(record.draft_id);if(!latestDraft||HTStudioPayload.fingerprint(latestDraft.payload,latestDraft.asset_url)!==localFingerprint)throw new Error('stale local revision');const latest=read(),current=latest.approvals.find(row=>row.id===approvalId);if(!current)throw new Error('\u0627\u062e\u062a\u0641\u0649 \u0637\u0644\u0628 \u0627\u0644\u0645\u0648\u0627\u0641\u0642\u0629 \u0645\u0646 \u0627\u0644\u062d\u0627\u0644\u0629 \u0627\u0644\u062d\u0627\u0644\u064a\u0629.');current.status=result.approval?.status||'approved';current.approved_at=new Date().toISOString();current.preflight_checked_at=result.approval?.preflight_checked_at||current.preflight_checked_at;const pf=latest.preflights[current.draft_id];if(pf&&current.preflight_checked_at)pf.checked_at=current.preflight_checked_at;event(latest,'approved',current,'\u0627\u0639\u062a\u0645\u0627\u062f \u0635\u0631\u064a\u062d \u0645\u0646 \u0627\u0644\u0645\u0627\u0644\u0643 \u0628\u0639\u062f \u0625\u0639\u0627\u062f\u0629 \u0641\u062d\u0635 \u0627\u0644\u062e\u0627\u062f\u0645.');write(latest);render();return current}
async function reject(approvalId){const state=read(),record=state.approvals.find(row=>row.id===approvalId);if(!record||record.status!=='pending')throw new Error('\u0637\u0644\u0628 \u0627\u0644\u0645\u0648\u0627\u0641\u0642\u0629 \u063a\u064a\u0631 \u0645\u0648\u062c\u0648\u062f \u0623\u0648 \u0644\u0645 \u064a\u0639\u062f \u0628\u0627\u0646\u062a\u0638\u0627\u0631 \u0627\u0644\u0645\u0648\u0627\u0641\u0642\u0629.');const ownerAtStart=ownerId,api=window.HTStudioComposer?.requestApi;if(typeof api!=='function')throw new Error('\u0627\u062a\u0635\u0627\u0644 \u0627\u0644\u062e\u0627\u062f\u0645 \u063a\u064a\u0631 \u0645\u062a\u0627\u062d.');let result;try{result=await api('/api/v1/studio/approvals/'+encodeURIComponent(approvalId)+'/decision',{method:'POST',body:JSON.stringify({decision:'rejected'})})}catch(error){void loadRemoteWorkflow();throw error}if(ownerId!==ownerAtStart)throw new Error('\u062a\u063a\u064a\u0631 \u0627\u0644\u062d\u0633\u0627\u0628 \u0623\u062b\u0646\u0627\u0621 \u0627\u0644\u0631\u0641\u0636\u061b \u062a\u0645 \u062a\u062c\u0627\u0647\u0644 \u0627\u0644\u0646\u062a\u064a\u062c\u0629.');const latest=read(),current=latest.approvals.find(row=>row.id===approvalId);if(!current)throw new Error('\u0627\u062e\u062a\u0641\u0649 \u0637\u0644\u0628 \u0627\u0644\u0645\u0648\u0627\u0641\u0642\u0629 \u0645\u0646 \u0627\u0644\u062d\u0627\u0644\u0629 \u0627\u0644\u062d\u0627\u0644\u064a\u0629.');current.status=result.approval?.status||'rejected';current.completed_at=new Date().toISOString();event(latest,'rejected',current,'\u0631\u0641\u0636 \u0627\u0644\u0645\u0627\u0644\u0643 \u0637\u0644\u0628 \u0627\u0644\u0645\u0648\u0627\u0641\u0642\u0629 \u0639\u0644\u0649 \u0627\u0644\u062e\u0627\u062f\u0645.');write(latest);render();return current}
async function dryRun(approvalId){
 if(inFlightDryRuns.has(approvalId))throw new Error('\u0645\u062d\u0627\u0643\u0627\u0629 \u0647\u0630\u0647 \u0627\u0644\u0645\u0633\u0648\u062f\u0629 \u0642\u064a\u062f \u0627\u0644\u062a\u0646\u0641\u064a\u0630 \u0628\u0627\u0644\u0641\u0639\u0644.');inFlightDryRuns.add(approvalId);const ownerAtStart=ownerId;
 try{
  const state=read(),record=state.approvals.find(row=>row.id===approvalId);if(!record||record.status!=='approved')throw new Error('\u0644\u0627 \u064a\u0645\u0643\u0646 \u0628\u062f\u0621 \u0627\u0644\u0645\u062d\u0627\u0643\u0627\u0629 \u062f\u0648\u0646 \u0645\u0648\u0627\u0641\u0642\u0629 \u0635\u0631\u064a\u062d\u0629.');const draft=draftById(record.draft_id);if(!draft||draft.persistence_mode!=='supabase'||draft.payload_fingerprint!==record.draft_payload_fingerprint||HTStudioPayload.fingerprint(draft.payload,draft.asset_url)!==record.draft_payload_fingerprint_local)throw new Error('\u0627\u0644\u0645\u0633\u0648\u062f\u0629 \u062a\u063a\u064a\u0631\u062a \u0623\u0648 \u0644\u0645 \u062a\u062a\u0645 \u0645\u0632\u0627\u0645\u0646\u062a\u0647\u0627\u061b \u0627\u062d\u0641\u0638\u0647\u0627 \u0648\u0627\u0637\u0644\u0628 \u0645\u0648\u0627\u0641\u0642\u0629 \u062c\u062f\u064a\u062f\u0629.');
  if(typeof window.HTStudioComposer?.runDryRun!=='function')throw new Error('\u0645\u062d\u0631\u0643 \u0627\u0644\u0645\u062d\u0627\u0643\u0627\u0629 \u063a\u064a\u0631 \u0645\u062a\u0627\u062d \u0641\u064a \u0647\u0630\u0647 \u0627\u0644\u0648\u0627\u062c\u0647\u0629.');
  const payloadFingerprint=record.draft_payload_fingerprint;let report;try{report=await window.HTStudioComposer.runDryRun(record.draft_id,record.id)}catch(error){void loadRemoteWorkflow();throw error}
  if(ownerId!==ownerAtStart)throw new Error('\u062a\u063a\u064a\u0631 \u0627\u0644\u0645\u0633\u062a\u062e\u062f\u0645 \u0623\u062b\u0646\u0627\u0621 \u0627\u0644\u0645\u062d\u0627\u0643\u0627\u0629\u061b \u062a\u0645 \u062a\u062c\u0627\u0647\u0644 \u0627\u0644\u0646\u062a\u064a\u062c\u0629 \u0648\u0644\u0645 \u062a\u064f\u062d\u0641\u0638 \u0641\u064a \u062d\u0633\u0627\u0628 \u0622\u062e\u0631.');
  const currentState=read(),currentRecord=currentState.approvals.find(row=>row.id===approvalId),currentDraft=draftById(record.draft_id);
  if(!currentRecord||currentRecord.status!=='approved'||!currentDraft||currentDraft.payload_fingerprint!==payloadFingerprint||HTStudioPayload.fingerprint(currentDraft.payload,currentDraft.asset_url)!==currentRecord.draft_payload_fingerprint_local)throw new Error('\u062a\u063a\u064a\u0631\u062a \u0627\u0644\u062c\u0644\u0633\u0629 \u0623\u0648 \u0627\u0644\u0645\u0633\u0648\u062f\u0629 \u0623\u0648 \u0627\u0644\u0645\u0648\u0627\u0641\u0642\u0629 \u0623\u062b\u0646\u0627\u0621 \u0627\u0644\u0645\u062d\u0627\u0643\u0627\u0629\u061b \u062a\u062c\u0627\u0647\u0644\u0646\u0627 \u0627\u0644\u0646\u062a\u064a\u062c\u0629 \u0648\u0623\u0628\u0642\u064a\u0646\u0627 \u0627\u0644\u062d\u0627\u0644\u0629 \u062f\u0648\u0646 \u062a\u0639\u062f\u064a\u0644.');
  const safe=report&&report.simulation_only===true&&report.external_side_effects===false&&report.publish_attempted===false&&report.external_network_requests===0&&report.database_writes===0&&report.retry_safe===true&&report.persistence_mode==='none';if(!safe||report.idempotency_key!==currentRecord.preflight_idempotency_key)throw new Error('\u0631\u0641\u0636\u062a \u0627\u0644\u0648\u0627\u062c\u0647\u0629 \u0646\u062a\u064a\u062c\u0629 \u0645\u062d\u0627\u0643\u0627\u0629 \u0644\u0627 \u062a\u0637\u0627\u0628\u0642 \u0636\u0648\u0627\u0628\u0637 \u0627\u0644\u0623\u0645\u0627\u0646 \u0623\u0648 \u0646\u0633\u062e\u0629 \u0627\u0644\u0645\u062d\u062a\u0648\u0649 \u0627\u0644\u0645\u0639\u062a\u0645\u062f\u0629.');
  if(report.approval?.status!=='dry_run_completed')throw new Error('\u0644\u0645 \u064a\u0624\u0643\u062f \u0627\u0644\u062e\u0627\u062f\u0645 \u062d\u0641\u0638 \u0627\u0643\u062a\u0645\u0627\u0644 \u0627\u0644\u0645\u062d\u0627\u0643\u0627\u0629.');
  if(report.overall_status!=='completed'||!Array.isArray(report.results)||!report.results.every(result=>result.status==='simulated'&&(result.steps||[]).every(step=>step.external_call===false)))throw new Error('\u0646\u062a\u064a\u062c\u0629 \u0627\u0644\u0645\u062d\u0627\u0643\u0627\u0629 \u063a\u064a\u0631 \u0645\u0643\u062a\u0645\u0644\u0629 \u0623\u0648 \u0644\u0627 \u062a\u0637\u0627\u0628\u0642 \u0639\u0642\u062f \u0627\u0644\u0645\u062d\u0627\u0643\u0627\u0629 \u0627\u0644\u0622\u0645\u0646\u0629.');
  currentRecord.status='dry_run_completed';currentRecord.completed_at=report.approval.completed_at||new Date().toISOString();currentRecord.simulation_id=report.simulation_id;currentRecord.live_publish_ready=report.live_publish_ready===true;currentRecord.missing_permissions=report.missing_permissions||[];currentRecord.simulation_summary=report.results.map(result=>result.summary).join(' ');event(currentState,'dry_run_completed',currentRecord,'\u0627\u0643\u062a\u0645\u0644\u062a \u0645\u062d\u0627\u0643\u0627\u0629 \u0627\u0644\u062e\u0644\u0641\u064a\u0629 \u0648\u0633\u064f\u062c\u0644\u062a \u0639\u0644\u0649 \u0627\u0644\u062e\u0627\u062f\u0645 \u062f\u0648\u0646 \u0646\u0634\u0631 \u0623\u0648 \u0623\u062b\u0631 \u062e\u0627\u0631\u062c\u064a.');write(currentState);render();return report
 }finally{inFlightDryRuns.delete(approvalId)}
}
function node(tag,cls,text){const el=document.createElement(tag);if(cls)el.className=cls;if(text!==undefined)el.textContent=text;return el}
// The post exists on the platform; only a follow-up step (first comment or read-back) failed.
const PUBLISHED_FOLLOWUP_CODES = new Set(['facebook_post_created_followup_failed', 'instagram_publish_succeeded_readback_failed']);
function publishedWithWarning(job) {
 return !!job && typeof job === 'object' && job.status === 'failed_permanent' && PUBLISHED_FOLLOWUP_CODES.has(job.error_code);
}
function jobWarning(job, now = Date.now()) {
 if (!job || typeof job !== 'object') return null;
 if (publishedWithWarning(job)) {
  return 'نُشر المنشور فعلاً، لكن خطوة لاحقة لم تكتمل (التعليق الأول أو قراءة رابط المنشور). افتح المنصة وتحقق، وأضف التعليق يدوياً إن لزم؛ لا تعاود النشر.';
 }
 if (job.status === 'uncertain') {
  return '\u0646\u062a\u064a\u062c\u0629 \u0627\u0644\u0646\u0634\u0631 \u063a\u064a\u0631 \u0645\u0624\u0643\u062f\u0629 \u0648\u0642\u062f \u064a\u0643\u0648\u0646 \u0627\u0644\u0645\u0646\u0634\u0648\u0631 \u0642\u062f \u0646\u064f\u0634\u0631 \u0641\u0639\u0644\u0627\u064b. \u062a\u062d\u0642\u0642 \u064a\u062f\u0648\u064a\u0627\u064b \u0645\u0646 \u0627\u0644\u0645\u0646\u0635\u0629 \u0642\u0628\u0644 \u0623\u064a \u0625\u0639\u0627\u062f\u0629 \u0645\u062d\u0627\u0648\u0644\u0629\u061b \u0644\u0627 \u062a\u0639\u0627\u0648\u062f \u0627\u0644\u0646\u0634\u0631.';
 }
 if (job.status === 'failed_permanent') {
  return '\u0641\u0634\u0644 \u0646\u0647\u0627\u0626\u064a: \u0623\u0648\u0642\u0641\u062a \u0627\u0644\u0645\u062d\u0627\u0648\u0644\u0627\u062a \u0627\u0644\u062a\u0644\u0642\u0627\u0626\u064a\u0629. \u0631\u0627\u062c\u0639 \u0631\u0645\u0632 \u0627\u0644\u062e\u0637\u0623 \u0648\u0633\u062c\u0644 \u0627\u0644\u0645\u0647\u0645\u0629 \u0642\u0628\u0644 \u0625\u0646\u0634\u0627\u0621 \u0645\u062d\u0627\u0648\u0644\u0629 \u062c\u062f\u064a\u062f\u0629.';
 }
 const lock = Date.parse(job.locked_until || '');
 if (job.execution_mode === 'live' && job.status === 'preparing' && Number.isFinite(lock) && lock < now) {
  if (job.publish_started_at) {
   return '\u0628\u062f\u0623\u062a \u0639\u0645\u0644\u064a\u0629 \u0627\u0644\u0646\u0634\u0631 \u0648\u0644\u0645 \u062a\u064f\u0624\u0643\u062f \u0646\u062a\u064a\u062c\u062a\u0647\u0627 \u0628\u0639\u062f \u0627\u0646\u062a\u0647\u0627\u0621 \u0627\u0644\u0642\u0641\u0644. \u062a\u062d\u0642\u0642 \u064a\u062f\u0648\u064a\u0627\u064b \u0645\u0646 \u0627\u0644\u0645\u0646\u0635\u0629 \u0648\u0644\u0627 \u062a\u0639\u0627\u0648\u062f \u0627\u0644\u0646\u0634\u0631.';
  }
  return '\u0627\u0646\u062a\u0647\u0649 \u0642\u0641\u0644 \u0627\u0644\u062a\u0647\u064a\u0626\u0629 \u0644\u0645\u0647\u0645\u0629 LIVE. \u0631\u0627\u062c\u0639 \u0627\u0644\u0645\u0647\u0645\u0629 \u064a\u062f\u0648\u064a\u0627\u064b \u0642\u0628\u0644 \u0623\u064a \u0625\u0639\u0627\u062f\u0629 \u0645\u062d\u0627\u0648\u0644\u0629\u061b \u0644\u0627 \u062a\u0648\u062c\u062f \u0625\u0639\u0627\u062f\u0629 \u0646\u0634\u0631 \u062a\u0644\u0642\u0627\u0626\u064a\u0629.';
 }
 return null;
}function statusText(status){return {pending:'بانتظار الموافقة',approved:'تمت الموافقة · بانتظار التنفيذ حسب وضع الجدول',rejected:'مرفوض',preflight_blocked:'أوقفه فحص الصلاحيات',schedule_expired:'انقضى موعد الجدولة',preflight_expired:'انتهت صلاحية فحص جاهزية المنشور · أعد الفحص',dry_run_completed:'اكتملت محاكاة الخلفية · لا نشر',cancelled:'أُلغي الطلب',superseded:'المسودة تغيرت · طلب قديم'}[status]||status}
function platformText(items){return (items||[]).map(x=>({youtube:'YouTube',facebook:'Facebook',instagram:'Instagram'}[x]||x)).join(' · ')}
function formatDateTime(value){return window.HTStudioDate?.format?.(value)||new Date(value).toLocaleString('ar')}
function scheduleModeForPlatforms(platforms){const list=Array.isArray(platforms)?platforms:[];const keys=[];if(list.includes('facebook'))keys.push('facebook_news_publish');if(list.includes('instagram'))keys.push('instagram_reels_publish');const schedules=Array.isArray(remoteState.schedules)?remoteState.schedules:[];const matching=schedules.filter(item=>item&&keys.includes(item.target_key));const enabled=matching.filter(item=>item.enabled);if(enabled.some(item=>item.execution_mode==='live'))return 'live';if(enabled.length)return 'dry_run';if(matching.some(item=>item.execution_mode==='live'))return 'live';if(matching.length)return 'dry_run';return 'unknown'}
function approvalForDraft(state,draft){return state.approvals.find(row=>row.draft_id===draft.id&&row.draft_payload_fingerprint===draft.payload_fingerprint&&scheduleFuture(draft)&&['pending','approved','dry_run_completed'].includes(row.status))||null}
function renderCalendar(state){const grid=$('calendarGrid'),upcoming=$('calendarUpcoming');if(!grid||!upcoming)return;grid.replaceChildren();upcoming.replaceChildren();const drafts=HTStudioDrafts.list().filter(row=>row.payload?.scheduled_for&&Number.isFinite(new Date(row.payload.scheduled_for).getTime())).sort((a,b)=>new Date(a.payload.scheduled_for)-new Date(b.payload.scheduled_for));$('calendarMonthLabel').textContent=monthCursor.toLocaleDateString('ar',{month:'long',year:'numeric',numberingSystem:'latn'});const year=monthCursor.getFullYear(),month=monthCursor.getMonth(),offset=new Date(year,month,1).getDay(),days=new Date(year,month+1,0).getDate();for(let i=0;i<offset;i++)grid.appendChild(node('div','calendar-day calendar-day-empty',''));for(let day=1;day<=days;day++){const today=new Date(),isToday=today.getFullYear()===year&&today.getMonth()===month&&today.getDate()===day;const cell=node('div',isToday?'calendar-day calendar-day-today':'calendar-day');cell.appendChild(node('span','calendar-day-number',String(day)));const dayRows=drafts.filter(row=>{const date=new Date(row.payload.scheduled_for);return date.getFullYear()===year&&date.getMonth()===month&&date.getDate()===day});dayRows.slice(0,2).forEach(row=>{const chip=node('div','calendar-event-chip',row.title||'مسودة');chip.title=platformText(row.payload.target_platforms);cell.appendChild(chip)});if(dayRows.length>2)cell.appendChild(node('small','calendar-more','+'+(dayRows.length-2)));grid.appendChild(cell)}if(!drafts.length){upcoming.appendChild(node('div','empty','لا توجد مسودات محفوظة بموعد جدولة.'));return}const future=drafts.filter(row=>new Date(row.payload.scheduled_for)>=new Date());if(!future.length){upcoming.appendChild(node('div','empty','لا توجد مواعيد قادمة؛ يمكنك مراجعة المواعيد السابقة في التقويم.'));return}future.slice(0,20).forEach(draft=>{const item=node('article','upcoming-item');item.appendChild(node('strong','',draft.title||'مسودة بدون عنوان'));item.appendChild(node('span','upcoming-date',formatDateTime(draft.payload.scheduled_for)));item.appendChild(node('span','upcoming-platforms',platformText(draft.payload.target_platforms)));const approval=approvalForDraft(state,draft),preflight=state.preflights[draft.id],ready=preflightReady(preflight,draft);if(approval){item.appendChild(node('span','workflow-status status-'+approval.status,statusText(approval.status)))}else if(ready&&new Date(draft.payload.scheduled_for)>new Date()){if(preflight.missing_permissions?.length)item.appendChild(node('span','workflow-hint','المحاكاة فقط متاحة؛ النشر الحي محجوب حتى منح الصلاحيات: '+preflight.missing_permissions.join(', ')));const schedMode=scheduleModeForPlatforms(draft.payload?.target_platforms);const button=node('button','secondary',schedMode==='live'?'طلب موافقة للنشر المجدول':schedMode==='dry_run'?'طلب موافقة للمحاكاة':'طلب موافقة للجدولة');button.type='button';button.addEventListener('click',()=>{button.disabled=true;requestApproval(draft.id).catch(error=>window.htNotify(error.message)).finally(()=>{button.disabled=false})});item.appendChild(button)}else{item.appendChild(node('span','workflow-hint',preflight?.blocking_checks?.length?'المحاكاة محجوبة بسبب: '+preflight.blocking_checks.map(message=>window.htLocalizeStudioMessage?.(message)||message).join('، '):preflight?'نتيجة فحص جاهزية المنشور غير صالحة أو منتهية؛ أعد الفحص.':'احفظ المسودة واجتز فحص جاهزية المنشور لتفعيل الموافقة'))}upcoming.appendChild(item)})}
function approvalPreviewText(draft,platforms){const payload=draft&&draft.payload;if(!payload||typeof payload!=='object')return '';const variants=payload.variants&&typeof payload.variants==='object'?payload.variants:{};let text='';for(const platform of Array.isArray(platforms)?platforms:[]){const variant=variants[platform]&&typeof variants[platform]==='object'?variants[platform]:{};text=variant.message||variant.caption||variant.description||'';if(text)break}text=String(text||payload.master_text||'').trim();return text.length>320?text.slice(0,320)+'\u2026':text}
function approvalMediaNote(draft){const media=draft&&draft.payload&&draft.payload.media;if(!media||typeof media!=='object')return '';if(media.media_type==='video'){const seconds=Number(media.duration_sec);return 'مرفق: فيديو'+(Number.isFinite(seconds)&&seconds>0?' · '+Math.round(seconds)+' ث':'')}if(media.media_type==='image')return 'مرفق: صورة';if(media.media_type==='carousel')return 'مرفق: عدة صور';return ''}
function renderQueue(state){
 const host=$('approvalQueue'),log=$('workflowEventLog');if(!host||!log)return;host.replaceChildren();const rows=state.approvals;
 const counts={pending:rows.filter(x=>x.status==='pending').length,approved:rows.filter(x=>x.status==='approved').length,dry:rows.filter(x=>x.status==='dry_run_completed').length};$('workflowPendingCount').textContent=String(counts.pending);$('workflowApprovedCount').textContent=String(counts.approved);$('workflowDryRunCount').textContent=String(counts.dry);
 if(!rows.length)host.appendChild(node('div','empty','\u0644\u0627 \u062a\u0648\u062c\u062f \u0637\u0644\u0628\u0627\u062a \u0645\u0648\u0627\u0641\u0642\u0629 \u0645\u062d\u0641\u0648\u0638\u0629 \u0639\u0644\u0649 \u0627\u0644\u062e\u0627\u062f\u0645.'));
 let actionablePending=0;
 rows.forEach(record=>{const card=node('article','approval-item'),draft=draftById(record.draft_id),changed=['pending','approved'].includes(record.status)&&(!draft||draft.persistence_mode!=='supabase'||draft.payload_fingerprint!==record.draft_payload_fingerprint),scheduleExpired=['pending','approved'].includes(record.status)&&!changed&&!scheduleFuture(draft),displayStatus=changed?'superseded':scheduleExpired?'schedule_expired':record.status;const head=node('div','approval-head');head.appendChild(node('strong','',draft?.title||record.title||'\u0645\u0633\u0648\u062f\u0629'));head.appendChild(node('span','workflow-status status-'+displayStatus,statusText(displayStatus)));card.appendChild(head);card.appendChild(node('span','upcoming-date',formatDateTime(record.scheduled_for)));card.appendChild(node('span','upcoming-platforms',platformText(record.target_platforms)));const previewText=approvalPreviewText(draft,record.target_platforms);if(previewText)card.appendChild(node('p','approval-text',previewText));const mediaNote=approvalMediaNote(draft);if(mediaNote)card.appendChild(node('small','workflow-hint approval-media-note',mediaNote));
  if(record.status==='pending'&&!changed&&!scheduleExpired){actionablePending++;const actions=node('div','approval-actions'),yes=node('button','','\u0627\u0639\u062a\u0645\u0627\u062f \u0635\u0631\u064a\u062d');yes.type='button';yes.addEventListener('click',async()=>{const confirmMode=scheduleModeForPlatforms(record.target_platforms);const confirmMsg=confirmMode==='live'?'تأكيد اعتماد هذه المسودة للنشر المجدول الفعلي (LIVE) عند حلول موعدها؟':confirmMode==='dry_run'?'تأكيد اعتماد هذه المسودة للتنفيذ في وضع المحاكاة (DRY_RUN) فقط؟ لن يتم نشرها فعلياً.':'تأكيد اعتماد هذه المسودة للتنفيذ المجدول حسب وضع الجدول الفعّال عند حلول موعدها؟';if(!(await window.htConfirm(confirmMsg,{title:'اعتماد المسودة',confirmText:'اعتماد',cancelText:'إلغاء'})))return;yes.disabled=true;approve(record.id).catch(error=>window.htNotify(error.message)).finally(()=>{yes.disabled=false})});const no=node('button','secondary','\u0631\u0641\u0636');no.type='button';no.addEventListener('click',async()=>{if(!(await window.htConfirm('\u0631\u0641\u0636 \u0637\u0644\u0628 \u0627\u0644\u0645\u0648\u0627\u0641\u0642\u0629\u061f',{title:'رفض طلب الموافقة',confirmText:'رفض الطلب',cancelText:'إلغاء',danger:true})))return;no.disabled=true;reject(record.id).catch(error=>window.htNotify(error.message)).finally(()=>{no.disabled=false})});actions.append(yes,no);card.appendChild(actions)}else if(record.status==='approved'&&!changed&&!scheduleExpired&&scheduleModeForPlatforms(record.target_platforms)==='live'){card.appendChild(node('small','workflow-hint approval-live-note','يُنشر في موعده على المنصة. لإيقافه قبل الموعد احذف المسودة أو عدّلها.'))}else if(record.status==='approved'&&!changed&&!scheduleExpired){const run=node('button','secondary','\u062a\u0634\u063a\u064a\u0644 Dry Run \u0622\u0645\u0646');run.type='button';run.addEventListener('click',async()=>{if(run.disabled||!(await window.htConfirm('\u062a\u0634\u063a\u064a\u0644 \u0645\u062d\u0627\u0643\u0627\u0629 \u062e\u0644\u0641\u064a\u0629 \u0641\u0642\u0637\u061f \u0644\u0646 \u064a\u062a\u0645 \u0627\u0644\u0627\u062a\u0635\u0627\u0644 \u0628\u0623\u064a \u0645\u0646\u0635\u0629 \u062e\u0627\u0631\u062c\u064a\u0629 \u0623\u0648 \u0646\u0634\u0631 \u0645\u062d\u062a\u0648\u0649 \u0623\u0648 \u0643\u062a\u0627\u0628\u0629 \u0642\u0627\u0639\u062f\u0629 \u0628\u064a\u0627\u0646\u0627\u062a.',{title:'تأكيد المحاكاة الآمنة',confirmText:'تشغيل المحاكاة',cancelText:'إلغاء'})))return;run.disabled=true;run.textContent='\u062c\u0627\u0631\u064d \u062a\u0646\u0641\u064a\u0630 \u0627\u0644\u0645\u062d\u0627\u0643\u0627\u0629\u2026';try{await dryRun(record.id)}catch(error){window.htNotify(error.message)}finally{run.disabled=false;run.textContent='\u062a\u0634\u063a\u064a\u0644 Dry Run \u0622\u0645\u0646'}});card.appendChild(run)}
  if(record.simulation_id){card.appendChild(node('small','workflow-hint','\u0645\u0639\u0631\u0651\u0641 \u0627\u0644\u0645\u062d\u0627\u0643\u0627\u0629: '+record.simulation_id));if(record.simulation_summary)card.appendChild(node('span','workflow-hint',window.htLocalizeStudioMessage?.(record.simulation_summary)||record.simulation_summary));if(record.missing_permissions?.length)card.appendChild(node('span','workflow-hint','\u0627\u0644\u0646\u0634\u0631 \u0627\u0644\u062d\u064a \u0644\u0627 \u064a\u0632\u0627\u0644 \u0645\u062d\u062c\u0648\u0628\u0627\u064b: '+record.missing_permissions.join(', ')))}if(record.idempotency_key)card.appendChild(node('small','workflow-hint','\u0645\u0631\u062c\u0639 \u0641\u062d\u0635 \u062c\u0627\u0647\u0632\u064a\u0629 \u0627\u0644\u0645\u0646\u0634\u0648\u0631: '+String(record.preflight_idempotency_key||record.idempotency_key).slice(0,14)+'\u2026'));host.appendChild(card)});
 updatePendingApprovalsPill(actionablePending);
 log.replaceChildren();if(!state.events.length)log.appendChild(node('div','empty','\u0644\u0627 \u062a\u0648\u062c\u062f \u0623\u062d\u062f\u0627\u062b \u0645\u0633\u062c\u0644\u0629.'));state.events.slice(0,50).forEach(entry=>{const row=node('div','event-row');row.appendChild(node('span','event-time',formatDateTime(entry.created_at)));row.appendChild(node('strong','',entry.title||'\u0633\u064a\u0631 \u0627\u0644\u0639\u0645\u0644'));row.appendChild(node('span','event-message',entry.message));log.appendChild(row)})
}
function updatePendingApprovalsPill(count){const pill=$('pendingApprovalsPill');if(!pill)return;if(count>0){pill.textContent=count===1?'منشور واحد بانتظار موافقتك':count===2?'منشوران بانتظار موافقتك':count<=10?count+' منشورات بانتظار موافقتك':count+' منشوراً بانتظار موافقتك';pill.hidden=false}else{pill.textContent='';pill.hidden=true}}
function clearUI(){updatePendingApprovalsPill(0);const calendar=$('calendarGrid'),upcoming=$('calendarUpcoming'),queue=$('approvalQueue'),log=$('workflowEventLog');if(calendar){calendar.replaceChildren(node('div','empty','سجّل الدخول لعرض التقويم.'))}if(upcoming){upcoming.replaceChildren(node('div','empty','لا توجد بيانات مستخدم نشطة.'))}if(queue){queue.replaceChildren(node('div','empty','سجّل الدخول لعرض طلبات الموافقة.'))}if(log){log.replaceChildren(node('div','empty','لا توجد بيانات مستخدم نشطة.'))}['workflowPendingCount','workflowApprovedCount','workflowDryRunCount'].forEach(id=>{if($(id))$(id).textContent='0'});if($('calendarMonthLabel'))$('calendarMonthLabel').textContent='التقويم';if($('workflowStorageNotice'))$('workflowStorageNotice').textContent=''}
function remoteEventMessage(type){return ({draft_saved:'\u062d\u064f\u0641\u0638\u062a \u0627\u0644\u0645\u0633\u0648\u062f\u0629 \u0639\u0644\u0649 \u0627\u0644\u062e\u0627\u062f\u0645.',draft_archived:'\u0623\u064f\u0631\u0634\u0641\u062a \u0627\u0644\u0645\u0633\u0648\u062f\u0629.',approval_requested:'\u0623\u064f\u0646\u0634\u0626 \u0637\u0644\u0628 \u0645\u0648\u0627\u0641\u0642\u0629 \u0645\u062d\u0641\u0648\u0638.',approval_approved:'\u0627\u0639\u062a\u0645\u062f \u0627\u0644\u0645\u0627\u0644\u0643 \u0627\u0644\u0637\u0644\u0628.',approval_rejected:'\u0631\u0641\u0636 \u0627\u0644\u0645\u0627\u0644\u0643 \u0627\u0644\u0637\u0644\u0628.',approval_superseded:'\u0623\u064f\u0628\u0637\u0644 \u0637\u0644\u0628 \u0642\u062f\u064a\u0645 \u0628\u0633\u0628\u0628 \u062a\u063a\u064a\u0631 \u0627\u0644\u0646\u0633\u062e\u0629.',dry_run_completed:'\u0627\u0643\u062a\u0645\u0644\u062a \u0627\u0644\u0645\u062d\u0627\u0643\u0627\u0629 \u0627\u0644\u062e\u0644\u0641\u064a\u0629.',scheduled_job_queued:'\u0623\u064f\u0636\u064a\u0641\u062a \u0645\u0647\u0645\u0629 \u0645\u062c\u062f\u0648\u0644\u0629 \u0625\u0644\u0649 \u0642\u0627\u0626\u0645\u0629 \u0627\u0644\u0627\u0646\u062a\u0638\u0627\u0631.',publish_job_uncertain:'\u062a\u062d\u062a\u0627\u062c \u0645\u0647\u0645\u0629 \u0646\u0634\u0631 \u0625\u0644\u0649 \u0645\u0631\u0627\u062c\u0639\u0629 \u0628\u0633\u0628\u0628 \u0627\u0646\u062a\u0647\u0627\u0621 \u0645\u0647\u0644\u0629 \u0627\u0644\u062a\u0646\u0641\u064a\u0630.'})[type]||'\u062d\u062f\u062b \u0641\u064a \u0633\u064a\u0631 \u0627\u0644\u0639\u0645\u0644: '+type}
// Approvals and drafts are read again when the owner changes screen or returns to the tab, at most this often.
const REMOTE_REFRESH_MIN_MS=30000;
let lastRemoteLoadAt=0;
async function loadRemoteWorkflow(){const ownerAtStart=ownerId,api=window.HTStudioComposer?.requestApi;if(!ownerAtStart||typeof api!=='function')return;lastRemoteLoadAt=Date.now();try{const refreshDrafts=window.HTStudioComposer?.refreshServerDrafts;if(typeof refreshDrafts==='function')await refreshDrafts()}catch(_){}if(ownerId!==ownerAtStart)return;try{const remote=await api('/api/v1/studio/workflow-state');if(ownerId!==ownerAtStart)return;remoteState={schedules:remote.schedules||[],publish_jobs:remote.publish_jobs||[]};const state=read(),drafts=HTStudioDrafts.list();state.approvals=(remote.approvals||[]).map(row=>{const draft=drafts.find(item=>item.id===row.draft_id);return {...row,draft_payload_fingerprint:row.payload_fingerprint,draft_payload_fingerprint_local:draft?HTStudioPayload.fingerprint(draft.payload,draft.asset_url):null,title:draft?.title||'\u0645\u0633\u0648\u062f\u0629'}});const localEvents=state.events.filter(entry=>!entry.server_id);const serverEvents=(remote.events||[]).map(entry=>({id:entry.id,server_id:entry.id,type:entry.event_type,record_id:entry.approval_id||entry.draft_id||entry.job_id,title:drafts.find(item=>item.id===entry.draft_id)?.title||'\u0633\u064a\u0631 \u0627\u0644\u0639\u0645\u0644',message:remoteEventMessage(entry.event_type),created_at:entry.created_at}));state.events=[...serverEvents,...localEvents].sort((a,b)=>String(b.created_at).localeCompare(String(a.created_at))).slice(0,500);state.schedules=remoteState.schedules;state.publish_jobs=remoteState.publish_jobs;write(state);try{document.dispatchEvent(new CustomEvent('htstudio:workflow-updated',{detail:remoteState}))}catch(_){}render()}catch(error){if(ownerId!==ownerAtStart)return;if($('workflowStorageNotice'))$('workflowStorageNotice').textContent='\u062a\u0639\u0630\u0631 \u062a\u062d\u062f\u064a\u062b \u062d\u0627\u0644\u0629 \u0627\u0644\u0645\u0648\u0627\u0641\u0642\u0627\u062a \u0645\u0646 \u0627\u0644\u062e\u0627\u062f\u0645\u061b \u0646\u0639\u0631\u0636 \u0622\u062e\u0631 \u0646\u0633\u062e\u0629 \u0645\u062d\u0644\u064a\u0629 \u0645\u062a\u0627\u062d\u0629.'}}
async function saveAutomationSchedule(targetKey,card){
 const api=window.HTStudioComposer?.requestApi;
 if(typeof api!=='function')throw new Error('\u0627\u062a\u0635\u0627\u0644 \u0627\u0644\u062e\u0627\u062f\u0645 \u063a\u064a\u0631 \u0645\u062a\u0627\u062d \u062d\u0627\u0644\u064a\u0627\u064b.');
 const enabled=!!card.querySelector('[data-schedule-enabled]')?.checked;
 const slotInputs=[...card.querySelectorAll('[data-schedule-slot]')];
 const slots=slotInputs.map(input=>input.value).filter(Boolean);
 if(slots.length>5)throw new Error('\u0627\u0644\u062d\u062f \u0627\u0644\u0623\u0642\u0635\u0649 5 \u0623\u0648\u0642\u0627\u062a \u0644\u0643\u0644 \u0647\u062f\u0641.');
 if(new Set(slots).size!==slots.length)throw new Error('\u0644\u0627 \u062a\u0643\u0631\u0631 \u0627\u0644\u062a\u0648\u0642\u064a\u062a \u0646\u0641\u0633\u0647.');
 if(enabled&&!slots.length)throw new Error('\u0627\u062e\u062a\u0631 \u0645\u0648\u0639\u062f\u0627\u064b \u0648\u0627\u062d\u062f\u0627\u064b \u0639\u0644\u0649 \u0627\u0644\u0623\u0642\u0644 \u0642\u0628\u0644 \u062a\u0641\u0639\u064a\u0644 \u0627\u0644\u062c\u062f\u0648\u0644.');
 const executionMode=card.querySelector('[data-schedule-mode]')?.value||'dry_run';
 const approvalControl=card.querySelector('[data-approval-mode]');
 const approvalMode=approvalControl?(approvalControl.type==='checkbox'?(approvalControl.checked?'manual':'auto'):(approvalControl.value||'manual')):'manual';
 if(executionMode==='live'&&card.dataset.currentMode!=='live'&&!(await window.htConfirm('تأكيد التحويل إلى LIVE: سيسمح للنظام بإرسال المنشورات فعلياً فقط بعد وجود موافقة مسجلة واجتياز جميع فحوص الجاهزية. هل تؤكد التفعيل؟',{title:'تأكيد تفعيل النشر الحي',confirmText:'تفعيل LIVE',cancelText:'إبقاء Dry Run',danger:true}))){
   const modeControl=card.querySelector('[data-schedule-mode]');
   if(modeControl)modeControl.value=card.dataset.currentMode||'dry_run';
   return false;
  }
 if(executionMode==='live'&&approvalMode==='auto'&&!(card.dataset.currentMode==='live'&&card.dataset.currentApprovalMode==='auto')&&!(await window.htConfirm('بإزالة الإشارة سيُنشر كل منشور مجدول أو مولَّد على هذه المنصة في موعده بلا مراجعة منك.',{title:'تأكيد النشر التلقائي',confirmText:'نشر تلقائي',cancelText:'إبقاء الموافقة',danger:true}))){
   if(approvalControl&&approvalControl.type==='checkbox'){approvalControl.checked=true;if(typeof approvalControl.dispatchEvent==='function'&&typeof Event==='function')approvalControl.dispatchEvent(new Event('change'))}
   return false;
  }
 const payload={
  enabled,
  execution_mode:executionMode,
  approval_mode:approvalMode,
  require_approval:true,
  timezone:'Asia/Amman',
  schedule_slots:slots.map(local_time=>({local_time,weekdays:[0,1,2,3,4,5,6]}))
 };
 await api('/api/v1/studio/automation-schedules/'+encodeURIComponent(targetKey),{
  method:'PUT',
  headers:{'Content-Type':'application/json'},
  body:JSON.stringify(payload)
 });
 card.dataset.currentMode=executionMode;
 card.dataset.currentApprovalMode=approvalMode;
 card.dataset.currentEnabled=String(enabled);
 await loadRemoteWorkflow();
 return true;
}
function parseSlotTime24(value){
 const match=/^(\d{1,2}):(\d{2})(?::\d{2})?$/.exec(String(value||'').trim());
 if(!match)return null;
 const h24=Number(match[1]),min=Number(match[2]);
 if(!Number.isInteger(h24)||!Number.isInteger(min)||h24<0||h24>23||min<0||min>59)return null;
 const period=h24>=12?'PM':'AM';
 const hour12=h24%12===0?12:h24%12;
 return {hour12:String(hour12),minute:String(min).padStart(2,'0'),period};
}
function formatSlotTime24(hour12Str,minuteStr,period){
 if(!hour12Str||!minuteStr||!period)return '';
 const h12=Number(hour12Str),min=Number(minuteStr);
 if(!Number.isInteger(h12)||h12<1||h12>12||!Number.isInteger(min)||min<0||min>59)return '';
 let h24=h12%12;
 if(period==='PM')h24+=12;
 return String(h24).padStart(2,'0')+':'+String(min).padStart(2,'0');
}
function appendCustomScheduleSlot(host,value){
 const row=node('div','automation-slot-row');
 const parsed=parseSlotTime24(value);
 const hidden=document.createElement('input');hidden.type='hidden';hidden.dataset.scheduleSlot='true';hidden.value=parsed?formatSlotTime24(parsed.hour12,parsed.minute,parsed.period):'';
 const picker=node('div','automation-slot-picker');
 const hourSelect=document.createElement('select');hourSelect.className='automation-slot-hour';hourSelect.dataset.scheduleSlotHour='true';hourSelect.setAttribute('aria-label','الساعة');
 const hourPlaceholder=document.createElement('option');hourPlaceholder.value='';hourPlaceholder.textContent='اختر الوقت';hourSelect.appendChild(hourPlaceholder);
 for(let h=1;h<=12;h++){const opt=document.createElement('option');opt.value=String(h);opt.textContent=String(h);hourSelect.appendChild(opt)}
 const minuteSelect=document.createElement('select');minuteSelect.className='automation-slot-minute';minuteSelect.dataset.scheduleSlotMinute='true';minuteSelect.setAttribute('aria-label','الدقائق');
 const minPlaceholder=document.createElement('option');minPlaceholder.value='';minPlaceholder.textContent='--';minuteSelect.appendChild(minPlaceholder);
 const minuteValues=[];
 for(let m=0;m<60;m+=5)minuteValues.push(String(m).padStart(2,'0'));
 if(parsed&&!minuteValues.includes(parsed.minute)){minuteValues.push(parsed.minute);minuteValues.sort()}
 minuteValues.forEach(m=>{const opt=document.createElement('option');opt.value=m;opt.textContent=m;minuteSelect.appendChild(opt)});
 const periodSelect=document.createElement('select');periodSelect.className='automation-slot-period';periodSelect.dataset.scheduleSlotPeriod='true';periodSelect.setAttribute('aria-label','الفترة');
 const periodPlaceholder=document.createElement('option');periodPlaceholder.value='';periodPlaceholder.textContent='--';periodSelect.appendChild(periodPlaceholder);
 [['AM','ص'],['PM','م']].forEach(([val,lbl])=>{const opt=document.createElement('option');opt.value=val;opt.textContent=lbl;periodSelect.appendChild(opt)});
 if(parsed){hourSelect.value=parsed.hour12;minuteSelect.value=parsed.minute;periodSelect.value=parsed.period}else{hourSelect.value='';minuteSelect.value='';periodSelect.value=''}
 const syncHidden=source=>{
  if(source==='hour'&&!hourSelect.value){minuteSelect.value='';periodSelect.value='';hidden.value='';return}
  if(hourSelect.value){if(!minuteSelect.value)minuteSelect.value='00';if(!periodSelect.value)periodSelect.value='AM'}
  hidden.value=formatSlotTime24(hourSelect.value,minuteSelect.value,periodSelect.value);
 };
 hourSelect.addEventListener('change',()=>syncHidden('hour'));
 minuteSelect.addEventListener('change',()=>syncHidden('minute'));
 periodSelect.addEventListener('change',()=>syncHidden('period'));
 const separator=node('span','automation-slot-sep',':');separator.setAttribute('aria-hidden','true');
 picker.append(hourSelect,separator,minuteSelect,periodSelect);
 const remove=node('button','secondary automation-slot-remove','حذف');remove.type='button';remove.dataset.removeScheduleSlot='true';
 row.append(hidden,picker,remove);host.appendChild(row);return row;
}
function renderAutomation(){
 const host=$('automationScheduleList'),jobsHost=$('publishJobList');
 if(!host||!jobsHost)return;
 const schedules=remoteState.schedules||[],jobs=remoteState.publish_jobs||[];
 host.replaceChildren();
 const labels={
  facebook_news_generate:'Facebook \u00b7 \u062a\u0648\u0644\u064a\u062f \u0627\u0644\u0623\u062e\u0628\u0627\u0631',
  facebook_news_publish:'Facebook \u00b7 \u0646\u0634\u0631 \u0627\u0644\u0623\u062e\u0628\u0627\u0631',
  instagram_reels_generate:'Instagram \u00b7 \u062a\u0648\u0644\u064a\u062f Reels',
  instagram_reels_publish:'Instagram \u00b7 \u0646\u0634\u0631 Reels'
 };
 const statusLabel=value=>({
  queued:'\u0641\u064a \u0642\u0627\u0626\u0645\u0629 \u0627\u0644\u0627\u0646\u062a\u0638\u0627\u0631',preparing:'\u0642\u064a\u062f \u0627\u0644\u062a\u062c\u0647\u064a\u0632',publishing:'\u0642\u064a\u062f \u0627\u0644\u062a\u0646\u0641\u064a\u0630',
  succeeded:'\u0646\u062c\u062d\u062a',dry_run_completed:'\u0627\u0643\u062a\u0645\u0644\u062a \u0627\u0644\u0645\u062d\u0627\u0643\u0627\u0629',completed:'\u0627\u0643\u062a\u0645\u0644 \u0627\u0644\u0646\u0634\u0631',
  skipped_waiting_approval:'\u0628\u0627\u0646\u062a\u0638\u0627\u0631 \u0627\u0644\u0645\u0648\u0627\u0641\u0642\u0629',simulated:'\u0645\u062d\u0627\u0643\u0627\u0629 \u0645\u0643\u062a\u0645\u0644\u0629',
  failed_retryable:'\u0641\u0634\u0644\u062a \u00b7 \u0642\u0627\u0628\u0644\u0629 \u0644\u0625\u0639\u0627\u062f\u0629 \u0627\u0644\u0645\u062d\u0627\u0648\u0644\u0629',failed_permanent:'\u0641\u0634\u0644\u062a \u0646\u0647\u0627\u0626\u064a\u0627\u064b',
  uncertain:'\u0646\u062a\u064a\u062c\u0629 \u063a\u064a\u0631 \u0645\u0624\u0643\u062f\u0629 \u00b7 \u062a\u062a\u0637\u0644\u0628 \u0645\u0631\u0627\u062c\u0639\u0629',cancelled:'\u0645\u0644\u063a\u0627\u0629'
 }[value]||value||'\u063a\u064a\u0631 \u0645\u062d\u062f\u062f');
 const byTarget=new Map(schedules.map(item=>[item.target_key,item]));
 const grid=node('div','automation-status-grid');
 DEFAULT_AUTOMATION_SCHEDULES.forEach(def=>{
  const saved=byTarget.get(def.target_key);
  const item=saved||{
   target_key:def.target_key,enabled:false,execution_mode:'dry_run',
   approval_mode:'manual',require_approval:true,timezone:'Asia/Amman',
   schedule_slots:def.slots.map(local_time=>({local_time,weekdays:[0,1,2,3,4,5,6]}))
  };
  const card=node('article','automation-status-item automation-schedule-editor');
  const head=node('div','automation-status-head');
  const modeLabel=item.execution_mode==='live'?'LIVE':'DRY_RUN';
  head.append(node('strong','',labels[def.target_key]),node('span','workflow-status '+(item.enabled?'status-approved':'status-cancelled'),item.enabled?'\u0645\u0641\u0639\u0651\u0644 \u00b7 '+modeLabel:'\u0645\u062a\u0648\u0642\u0641'));
  card.appendChild(head);
  const toggleLabel=node('label','automation-schedule-toggle');
  const toggle=document.createElement('input');toggle.type='checkbox';toggle.checked=!!item.enabled;toggle.dataset.scheduleEnabled='true';
  toggleLabel.append(toggle,node('span','',item.enabled?'\u0627\u0644\u062c\u062f\u0648\u0644 \u0645\u0641\u0639\u0651\u0644':'\u062a\u0641\u0639\u064a\u0644 \u0647\u0630\u0627 \u0627\u0644\u062c\u062f\u0648\u0644'));
  card.appendChild(toggleLabel);
  card.dataset.currentMode=item.execution_mode||'dry_run';
  card.dataset.currentApprovalMode=item.approval_mode||'manual';
  card.dataset.currentEnabled=String(!!item.enabled);
  const publishTarget=def.target_key.endsWith('_publish');
  const modeField=node('label','automation-schedule-field');
  modeField.appendChild(node('span','','\u0648\u0636\u0639 \u0627\u0644\u062a\u0646\u0641\u064a\u0630'));
  const modeSelect=document.createElement('select');
  modeSelect.dataset.scheduleMode='true';
  [['dry_run','DRY_RUN'],['live','LIVE']].forEach(([value,label])=>{
   const option=document.createElement('option');option.value=value;option.textContent=label;modeSelect.appendChild(option);
  });
  modeSelect.value=item.execution_mode||'dry_run';
  modeSelect.disabled=!publishTarget;
  modeField.appendChild(modeSelect);
  card.appendChild(modeField);
  if(publishTarget){
   const approvalWrap=node('div','automation-approval-group');
   const approvalLabel=node('label','automation-schedule-toggle');
   const approvalCheckbox=document.createElement('input');
   approvalCheckbox.type='checkbox';
   approvalCheckbox.checked=(item.approval_mode||'manual')!=='auto';
   approvalCheckbox.dataset.approvalMode='true';
   approvalLabel.append(approvalCheckbox,node('span','','اطلب موافقتي قبل النشر'));
   const approvalHint=node('p','automation-status-meta automation-approval-hint');
   const syncApprovalHint=()=>{approvalHint.textContent=approvalCheckbox.checked?'كل منشور ينتظر في «الموافقات» حتى تعتمده.':'يُنشر كل منشور في موعده من تلقاء المنصة.'};
   approvalCheckbox.addEventListener('change',syncApprovalHint);
   syncApprovalHint();
   approvalWrap.append(approvalLabel,approvalHint);
   card.appendChild(approvalWrap);
  }
  const slotList=node('div','automation-slot-list');
  const slotValues=(item.schedule_slots||[]).map(slot=>slot.local_time).filter(Boolean);
  (slotValues.length?slotValues:def.slots).slice(0,5).forEach(value=>appendCustomScheduleSlot(slotList,value));
  const addSlot=node('button','secondary automation-slot-add','إضافة توقيت');
  addSlot.type='button';
  const refreshAddSlot=()=>{addSlot.disabled=slotList.querySelectorAll('[data-schedule-slot]').length>=5};
  addSlot.addEventListener('click',()=>{if(slotList.querySelectorAll('[data-schedule-slot]').length>=5)return;appendCustomScheduleSlot(slotList,'');refreshAddSlot()});
  slotList.addEventListener('click',event=>{if(event.target?.matches('[data-remove-schedule-slot]')){event.target.closest('.automation-slot-row')?.remove();refreshAddSlot()}});
  card.appendChild(slotList);
  card.appendChild(addSlot);
  refreshAddSlot();
  const statusMetaText=publishTarget
   ?'\u0627\u0644\u0645\u0646\u0637\u0642\u0629 \u0627\u0644\u0632\u0645\u0646\u064a\u0629: Asia/Amman \u00b7 \u0627\u0644\u0645\u0648\u0627\u0641\u0642\u0629: '+(item.approval_mode==='auto'?'غير مطلوبة (نشر تلقائي)':'مطلوبة قبل النشر')+' \u00b7 \u0627\u0644\u062a\u0646\u0641\u064a\u0630: '+modeLabel
   :'\u0627\u0644\u0645\u0646\u0637\u0642\u0629 \u0627\u0644\u0632\u0645\u0646\u064a\u0629: Asia/Amman \u00b7 \u0627\u0644\u062a\u0646\u0641\u064a\u0630: '+modeLabel;
  card.appendChild(node('p','automation-status-meta',statusMetaText));
  card.appendChild(node('p','automation-status-meta',item.enabled&&item.next_run_at?'\u0627\u0644\u062a\u0634\u063a\u064a\u0644 \u0627\u0644\u062a\u0627\u0644\u064a: '+formatDateTime(item.next_run_at):'\u0644\u0627 \u064a\u0648\u062c\u062f \u0645\u0648\u0639\u062f \u062a\u0634\u063a\u064a\u0644 \u0641\u0639\u0651\u0627\u0644.'));
  if(item.last_run_at)card.appendChild(node('p','automation-status-meta','\u0622\u062e\u0631 \u062a\u0634\u063a\u064a\u0644: '+formatDateTime(item.last_run_at)+' \u00b7 '+statusLabel(item.last_run_status)));
  if(item.last_error_code)card.appendChild(node('p','automation-error','\u0631\u0645\u0632 \u0627\u0644\u062e\u0637\u0623: '+item.last_error_code));
  const save=node('button','secondary automation-schedule-save','\u062d\u0641\u0638 \u0627\u0644\u062c\u062f\u0648\u0644');
  save.type='button';
  save.addEventListener('click',async()=>{
   save.disabled=true;save.textContent='\u062c\u0627\u0631\u064d \u0627\u0644\u062d\u0641\u0638\u2026';
   try{await saveAutomationSchedule(def.target_key,card)}
   catch(error){window.htNotify(error.message||'\u062a\u0639\u0630\u0631 \u062d\u0641\u0638 \u0627\u0644\u062c\u062f\u0648\u0644.')}
   finally{save.disabled=false;save.textContent='\u062d\u0641\u0638 \u0627\u0644\u062c\u062f\u0648\u0644'}
  });
  card.appendChild(save);
  grid.appendChild(card);
 });
 host.appendChild(grid);
 jobsHost.replaceChildren();
 if(!jobs.length){
  jobsHost.appendChild(node('div','empty','\u0644\u0627 \u062a\u0648\u062c\u062f \u0645\u0647\u0627\u0645 \u062a\u0634\u063a\u064a\u0644 \u0623\u0648 \u0646\u0634\u0631 \u0645\u0633\u062c\u0644\u0629 \u0628\u0639\u062f.'));
  return;
 }
 jobs.slice(0,20).forEach(job=>{
  const row=node('article','automation-job-row'),top=node('div','automation-status-head');
  top.appendChild(node('strong','',(labels[job.target_key]||job.platform||'\u0645\u0647\u0645\u0629')+' \u00b7 '+String(job.id||'').slice(0,8)));
  top.appendChild(node('span','workflow-status status-'+(job.status||'queued'),publishedWithWarning(job)?'نُشر مع تحذير':statusLabel(job.status)));
  row.appendChild(top);
  row.appendChild(node('p','automation-status-meta','\u0645\u0648\u0639\u062f \u0627\u0644\u0645\u0647\u0645\u0629: '+(job.scheduled_for?formatDateTime(job.scheduled_for):'\u063a\u064a\u0631 \u0645\u062d\u062f\u062f')+' \u00b7 \u0623\u064f\u0646\u0634\u0626\u062a: '+(job.created_at?formatDateTime(job.created_at):'\u2014')));
  const warning=jobWarning(job);if(warning){const warningNode=node('p','automation-job-warning',warning);warningNode.setAttribute('role','alert');row.appendChild(warningNode)}if(job.error_code)row.appendChild(node('p','automation-error','\u0631\u0645\u0632 \u0627\u0644\u062e\u0637\u0623: '+job.error_code));
  if(job.platform_post_url){
   try{const url=new URL(job.platform_post_url);if(url.protocol==='https:'){const a=node('a','automation-job-link','\u0641\u062a\u062d \u0627\u0644\u0645\u0646\u0634\u0648\u0631');a.href=url.href;a.target='_blank';a.rel='noopener noreferrer';row.appendChild(a)}}catch(_){}
  }
  jobsHost.appendChild(row);
 });
}
function getDraftStatus(draft){if(!draft||!draft.id)return {pendingApproval:false,ready:false,approvalStatus:null,preflightReady:false};const state=read();const activeApproval=state.approvals.find(row=>row.draft_id===draft.id&&(!draft.payload_fingerprint||!row.draft_payload_fingerprint||row.draft_payload_fingerprint===draft.payload_fingerprint)&&['pending','approved','dry_run_completed'].includes(row.status))||null;const pf=state.preflights[draft.id];const pfOk=preflightReady(pf,draft);const approvalStatus=activeApproval?activeApproval.status:null;return {pendingApproval:approvalStatus==='pending',ready:approvalStatus==='approved'||approvalStatus==='dry_run_completed'||pfOk,approvalStatus,preflightReady:pfOk};}function render(){if(!ownerId){clearUI();window.HTStudioDraftsScreen?.render?.();return}const state=read();renderCalendar(state);renderQueue(state);renderAutomation();window.HTStudioDraftsScreen?.render?.();if($('workflowStorageNotice'))$('workflowStorageNotice').textContent=storageWarning||''}function refreshRemoteIfStale(){if(!ownerId||Date.now()-lastRemoteLoadAt<REMOTE_REFRESH_MIN_MS)return;void loadRemoteWorkflow()}
function init(){if(!$('calendarGrid'))return;if(typeof window.addEventListener==='function')window.addEventListener('hashchange',refreshRemoteIfStale);if(typeof document.addEventListener==='function')document.addEventListener('visibilitychange',()=>{if(document.visibilityState==='visible')refreshRemoteIfStale()});$('calendarPrev').addEventListener('click',()=>{monthCursor=new Date(monthCursor.getFullYear(),monthCursor.getMonth()-1,1);render()});$('calendarNext').addEventListener('click',()=>{monthCursor=new Date(monthCursor.getFullYear(),monthCursor.getMonth()+1,1);render()});$('workflowRefresh')?.addEventListener('click',async event=>{const button=event.currentTarget;button.disabled=true;button.textContent='جارٍ التحديث…';try{await loadRemoteWorkflow()}finally{button.disabled=false;button.textContent='تحديث الحالة'}});render()}
window.HTStudioWorkflow={init,setUser(id){ownerId=typeof id==='string'&&id?id:null;if(!ownerId){storageWarning=null;remoteState={schedules:[],publish_jobs:[]}}render();if(ownerId)loadRemoteWorkflow()},refresh:render,refreshRemote:loadRemoteWorkflow,recordPreflight,requestApproval,approve,reject,dryRun,removeDraft,jobWarning,publishedWithWarning,getDraftStatus,scheduleModeForPlatforms,remoteState:()=>remoteState};
})();
