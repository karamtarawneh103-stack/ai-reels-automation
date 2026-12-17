(()=>{'use strict';
const PREFIX='ht_studio_drafts_v1:';let ownerId=null;
const unsafeKeys=new Set(['__proto__','prototype','constructor']);
function storageKey(){return ownerId?PREFIX+ownerId:null}
function assertSafeTree(value){if(!value||typeof value!=='object')return;for(const key of Object.keys(value)){if(unsafeKeys.has(key))throw new Error('ملف الاستيراد يحتوي مفاتيح غير آمنة.');assertSafeTree(value[key])}}
function list(){const key=storageKey();if(!key)return [];try{const rows=JSON.parse(localStorage.getItem(key)||'[]');return Array.isArray(rows)?rows.filter(row=>row&&typeof row.id==='string'&&row.payload&&typeof row.payload==='object'):[]}catch(_){return []}}
function persist(rows){const key=storageKey();if(!key)throw new Error('يلزم تسجيل الدخول لحفظ المسودات محلياً.');try{localStorage.setItem(key,JSON.stringify(rows))}catch(error){if(error&&(['QuotaExceededError','NS_ERROR_DOM_QUOTA_REACHED'].includes(error.name)||error.code===22||error.code===1014))throw new Error('مساحة التخزين المحلية ممتلئة. صدّر المسودات واحذف ما لا تحتاجه ثم أعد المحاولة.');throw new Error('تعذر الكتابة في التخزين المحلي لهذا المتصفح.') }}
function makeId(){return window.crypto&&crypto.randomUUID?crypto.randomUUID():'draft-'+Date.now()+'-'+Math.random().toString(16).slice(2)}
function save(draft){const rows=list();const now=new Date().toISOString();const index=rows.findIndex(row=>row.id===draft.id);const record={...draft,id:draft.id||makeId(),created_at:index>=0?rows[index].created_at:now,updated_at:now};if(index>=0)rows[index]=record;else rows.push(record);persist(rows);return record}
function remove(id){persist(list().filter(row=>row.id!==id))}
function duplicate(id){const source=list().find(row=>row.id===id);if(!source)throw new Error('المسودة غير موجودة.');return save({...source,id:null,title:(source.title||'مسودة')+' · نسخة',payload:JSON.parse(JSON.stringify(source.payload))})}
function allowedObject(value,allowed,label){if(!value||typeof value!=='object'||Array.isArray(value))throw new Error('بنية '+label+' غير صالحة.');assertSafeTree(value);for(const key of Object.keys(value)){if(!allowed.includes(key))throw new Error('حقل غير مسموح في '+label+': '+key)}return value}
function cleanString(value,label,max,nullable=true){if(value==null&&nullable)return null;if(typeof value!=='string'||value.length>max)throw new Error('قيمة '+label+' غير صالحة أو طويلة جداً.');return value}
function cleanNumber(value,label){if(value==null)return null;if(typeof value!=='number'||!Number.isFinite(value))throw new Error('قيمة '+label+' يجب أن تكون رقماً صالحاً.');return value}
function cleanHttpsUrl(value,label){const original=cleanString(value,label,2048);if(!original)return original;const text=original.trim();let parsed;try{parsed=new URL(text)}catch(_){throw new Error('رابط '+label+' غير صالح.')};if(parsed.protocol!=='https:'||parsed.username||parsed.password)throw new Error('رابط '+label+' يجب أن يكون HTTPS آمناً.');return text}
function sanitizeVariant(platform,raw){
 const fields={youtube:['title','description','tags','privacy_status','is_short','has_thumbnail'],facebook:['message','post_type','link_url','first_comment'],instagram:['caption','post_type','hashtags','has_cover']}[platform];
 const v=allowedObject(raw,fields,platform+' variant');
 if(platform==='youtube'){
  if(!Array.isArray(v.tags))throw new Error('قائمة وسوم YouTube غير صالحة.');
  return {title:cleanString(v.title,'YouTube title',100),description:cleanString(v.description,'YouTube description',5000),tags:v.tags.map(x=>cleanString(x,'YouTube tag',500,false)),privacy_status:['private','unlisted','public'].includes(v.privacy_status)?v.privacy_status:'private',is_short:!!v.is_short,has_thumbnail:!!v.has_thumbnail};
 }
 if(platform==='facebook')return {message:cleanString(v.message,'Facebook message',20000),post_type:['text','photo','video','reel'].includes(v.post_type)?v.post_type:'text',link_url:cleanHttpsUrl(v.link_url,'Facebook link'),first_comment:cleanString(v.first_comment,'Facebook comment',20000)};
 if(!Array.isArray(v.hashtags))throw new Error('قائمة وسوم Instagram غير صالحة.');
 return {caption:cleanString(v.caption,'Instagram caption',2200),post_type:['feed','reel','carousel'].includes(v.post_type)?v.post_type:'feed',hashtags:v.hashtags.map(x=>cleanString(x,'Instagram hashtag',100,false)),has_cover:!!v.has_cover};
}function sanitizeDraft(row){
 allowedObject(row,['id','title','payload','asset_url','created_at','updated_at'],'draft');
 const p=allowedObject(row.payload,['master_text','target_platforms','scheduled_for','media','variants'],'payload');
 if(!Array.isArray(p.target_platforms)||!p.target_platforms.length||p.target_platforms.length>3||p.target_platforms.some(x=>!['youtube','facebook','instagram'].includes(x))||new Set(p.target_platforms).size!==p.target_platforms.length)throw new Error('قائمة المنصات في المسودة غير صالحة.');
 const m=allowedObject(p.media||{},['media_type','mime_type','size_mb','duration_sec','aspect_ratio','has_public_url','item_count'],'media');
 if(!['none','image','video','carousel'].includes(m.media_type||'none'))throw new Error('نوع الوسيط غير صالح.');
 const variants=allowedObject(p.variants||{},['youtube','facebook','instagram'],'variants'),cleanVariants={};
 for(const platform of Object.keys(variants)){if(!p.target_platforms.includes(platform))throw new Error('يوجد تخصيص لمنصة غير محددة في المسودة.');cleanVariants[platform]=sanitizeVariant(platform,variants[platform])}
 return {id:cleanString(row.id,'draft id',128,false),title:cleanString(row.title,'draft title',120),asset_url:cleanHttpsUrl(row.asset_url,'media URL'),created_at:cleanString(row.created_at,'created_at',64),updated_at:cleanString(row.updated_at,'updated_at',64),payload:{master_text:cleanString(p.master_text||'','master_text',20000,false),target_platforms:[...p.target_platforms],scheduled_for:cleanString(p.scheduled_for,'scheduled_for',64),media:{media_type:m.media_type||'none',mime_type:cleanString(m.mime_type,'MIME type',128),size_mb:cleanNumber(m.size_mb,'media size'),duration_sec:cleanNumber(m.duration_sec,'media duration'),aspect_ratio:cleanNumber(m.aspect_ratio,'aspect ratio'),has_public_url:typeof m.has_public_url==='boolean'?m.has_public_url:(()=>{throw new Error('has_public_url must be boolean.')})(),item_count:m.item_count==null?null:(Number.isInteger(m.item_count)?m.item_count:(()=>{throw new Error('Carousel item count must be an integer.')})())},variants:cleanVariants}};
}
function exportJson(){return JSON.stringify({format:'ht-studio-local-drafts',version:1,exported_at:new Date().toISOString(),drafts:list()},null,2)}
function importJson(raw){if(typeof raw!=='string'||raw.length>1048576)throw new Error('ملف الاستيراد فارغ أو يتجاوز 1 MB.');let data;try{data=JSON.parse(raw)}catch(_){throw new Error('ملف JSON غير صالح.')};allowedObject(data,['format','version','exported_at','drafts'],'export');if(data.format!=='ht-studio-local-drafts'||data.version!==1||!Array.isArray(data.drafts)||data.drafts.length>500)throw new Error('بنية ملف المسودات غير صالحة.');const current=list();if(current.length+data.drafts.length>500)throw new Error('يتجاوز مجموع المسودات حد 500 مسودة.');const ids=new Set(current.map(row=>row.id));for(const rawDraft of data.drafts){const row=sanitizeDraft(rawDraft);if(ids.has(row.id))row.id=makeId();ids.add(row.id);row.updated_at=new Date().toISOString();current.push(row)}persist(current);return current.length}
window.HTStudioDrafts={setOwner(id){ownerId=typeof id==='string'&&id?id:null},list,save,remove,duplicate,exportJson,importJson};
})();
