// prettier-ignore
(() => {
const fs=require('fs');
const vm=require('vm');
const assert=require('assert');
const source=fs.readFileSync('control_api/static/js/studio_live_publish.js','utf8');
const start=source.indexOf('const PLATFORM_LABELS');
const end=source.indexOf('// end of publish decision helpers',start);
assert.ok(start>=0&&end>start,'publish decision helpers must exist');
const context=vm.createContext({Number,String,Set,Array});
vm.runInContext(source.slice(start,end),context,{filename:'live-publish-decisions.js'});
const classify=context.classifyPublishFailure,reserve=context.reserveIdempotencyKey,build=context.buildPublishRequest;
const failure=(status,errorCode)=>Object.assign(new Error('x'),{status,errorCode});

// A request recorded on the server without a result must never be retried blindly.
assert.equal(classify(failure(409,'duplicate_publish_in_flight')),'in_flight');
assert.equal(classify(failure(503,'idempotency_persist_failed')),'in_flight','a publish whose ledger write failed may already be live');

// Rejections before any platform call release the key.
for(const status of [400,401,403,404,409,422,429])assert.equal(classify(failure(status,'')),'nothing_sent','HTTP '+status);
assert.equal(classify(failure(409,'idempotency_key_conflict')),'nothing_sent');
for(const code of ['idempotency_store_unavailable','meta_graph_version_missing','media_url_unavailable','media_download_failed'])
 assert.equal(classify(failure(code==='idempotency_store_unavailable'||code==='meta_graph_version_missing'?503:502,code)),'nothing_sent',code);

// Anything whose outcome cannot be known keeps the key: network loss, proxy errors, unnamed 5xx, client-side aborts.
assert.equal(classify(new TypeError('Failed to fetch')),'unknown');
for(const status of [500,502,503,504])assert.equal(classify(failure(status,'')),'unknown','HTTP '+status);
assert.equal(classify(failure(0,'')),'unknown');
assert.equal(classify(null),'unknown');

// Key reservation: stable for the same content, fresh for different content or after release.
let counter=0;const create=()=>'key-'+(++counter);
const first=reserve(null,'{"a":1}',create);
assert.deepEqual({...first},{key:'key-1',signature:'{"a":1}'});
assert.strictEqual(reserve(first,'{"a":1}',create),first,'an unknown outcome must reuse the same key');
assert.equal(counter,1);
const changed=reserve(first,'{"a":2}',create);
assert.equal(changed.key,'key-2','changed content is a new publish intent');
assert.equal(reserve(null,'{"a":1}',create).key,'key-3','a released request gets a new key');

// The editor's snapshot becomes one request: each platform keeps its own text and type.
const video={id:'v1',media_type:'video',original_filename:'clip.mp4'},image={id:'i1',media_type:'image',original_filename:'pic.jpg'};
const snap=(payload)=>({draftId:null,title:'t',payload});
const plain=(value)=>JSON.parse(JSON.stringify(value));
const ytChannels=[
 {channel_id:'UC_HT_STUDIO_1',account_name:'HT STUDIO DESIGN',connection_status:'connected'},
 {channel_id:'UC_HT_LAB_2',account_name:'HT Studio Lab',connection_status:'connected'},
];
let plan=build(snap({master_text:'النص الأساسي',target_platforms:['youtube','facebook','instagram'],media:{asset_id:'v1',media_type:'video'},variants:{
 youtube:{youtube_channel_id:'UC_HT_STUDIO_1',title:'عنوان',description:'وصف يوتيوب',tags:['تقنية','تعليم'],privacy_status:'unlisted'},
 facebook:{message:'نص فيسبوك',post_type:'video',link_url:'https://example.com/a',first_comment:'https://example.com/c'},
 instagram:{caption:'نص إنستغرام #تقنية',post_type:'reel',hashtags:['تقنية','#تعليم']}}}),[video,image],true,ytChannels);
assert.deepEqual(plain(plan.problems),[]);
assert.deepEqual(plain(plan.request),{platforms:['youtube','facebook','instagram'],title:'عنوان',caption:'النص الأساسي',media_asset_id:'v1',
 youtube_channel_id:'UC_HT_STUDIO_1',youtube_privacy_status:'unlisted',facebook_post_type:'video',instagram_post_type:'reel',confirm_live:true,
 youtube_description:'وصف يوتيوب',youtube_tags:['تقنية','تعليم'],facebook_message:'نص فيسبوك',
 instagram_caption:'نص إنستغرام #تقنية\n\n#تعليم'},'a hashtag already in the caption is not repeated; the link is not sent with a video');
assert.ok(plan.lines[0].includes('HT STUDIO DESIGN'),'selected YouTube channel name must appear before publishing');

// Selecting a second connected YouTube channel sends its exact ID and shows its name before publishing.
let secondChannelPlan=build(snap({master_text:'نص',target_platforms:['youtube'],media:{asset_id:'v1',media_type:'video'},variants:{
 youtube:{youtube_channel_id:'UC_HT_LAB_2',title:'فيديو القناة الثانية',description:'وصف',tags:[],privacy_status:'private'}}}),[video,image],true,ytChannels);
assert.deepEqual(plain(secondChannelPlan.problems),[]);
assert.equal(secondChannelPlan.request.youtube_channel_id,'UC_HT_LAB_2');
assert.ok(secondChannelPlan.lines[0].includes('HT Studio Lab'));
assert.equal(plan.notes.length,2,'the link and first comment that are not sent are reported, not dropped silently');
assert.equal(plan.lines.length,4,'one summary line per platform plus the media line');

// A platform with no text of its own uses the shared text; a text post carries its link.
plan=build(snap({master_text:'مشترك',target_platforms:['facebook'],media:{asset_id:null,media_type:'none'},variants:{facebook:{message:null,post_type:'text',link_url:'https://example.com/a'}}}),[],true);
assert.deepEqual(plain(plan.problems),[]);
assert.equal(plan.request.facebook_message,'مشترك');
assert.equal(plan.request.facebook_link_url,'https://example.com/a');
assert.equal(plan.request.media_asset_id,null);
assert.ok(!('youtube_description' in plan.request)&&!('instagram_caption' in plan.request),'unselected platforms send nothing');

// Instagram: Feed with an image is an image post, Feed with a video becomes a Reel (with a note), Carousel is blocked.
const ig=(post_type,asset_id)=>build(snap({master_text:'نص',target_platforms:['instagram'],media:{asset_id},variants:{instagram:{caption:null,post_type,hashtags:[]}}}),[video,image],true);
assert.equal(ig('feed','i1').request.instagram_post_type,'image');
assert.deepEqual(plain(ig('feed','i1').problems),[]);
assert.equal(ig('feed','v1').request.instagram_post_type,'reel');
assert.equal(ig('feed','v1').notes.length,1);
assert.equal(ig('reel','i1').problems.length,1,'a Reel cannot be made from an image');
assert.ok(ig('carousel','i1').problems[0].includes('Carousel'));
assert.equal(ig('reel',null).problems.length,1,'Instagram always needs a media file');

// Problems that would otherwise fail on one platform after another has published.
const problemsOf=(payload,items,ready)=>plain(build(snap(payload),items||[video,image],ready!==false).problems);
assert.equal(problemsOf({target_platforms:[],variants:{}}).length,1,'no platform selected');
assert.equal(problemsOf({master_text:'x',target_platforms:['youtube'],media:{asset_id:'v1'},variants:{youtube:{title:'t',description:null,tags:[]}}}).length,1,'YouTube requires selecting a channel');
assert.ok(problemsOf({master_text:'x',target_platforms:['youtube'],media:{asset_id:'v1'},variants:{youtube:{title:'t',description:null,tags:[]}}})[0].includes('اختر قناة YouTube'));
assert.equal(problemsOf({master_text:'x',target_platforms:['youtube'],media:{asset_id:'v1'},variants:{youtube:{youtube_channel_id:'UC_HT_STUDIO_1',title:'',description:null,tags:[]}}}).length,1,'YouTube needs a title');
assert.equal(problemsOf({master_text:'x',target_platforms:['youtube'],media:{asset_id:'i1'},variants:{youtube:{youtube_channel_id:'UC_HT_STUDIO_1',title:'t',tags:[]}}}).length,1,'YouTube needs a video');
assert.equal(problemsOf({master_text:'',target_platforms:['facebook'],media:{},variants:{facebook:{post_type:'text'}}}).length,1,'a text post needs text');
assert.equal(problemsOf({master_text:'',target_platforms:['facebook'],media:{},variants:{facebook:{post_type:'text',link_url:'https://example.com/a'}}}).length,0,'a link alone is a valid text post');
assert.equal(problemsOf({master_text:'x'.repeat(2201),target_platforms:['instagram'],media:{asset_id:'v1'},variants:{instagram:{post_type:'reel',hashtags:[]}}}).length,1,'Instagram caption limit');
assert.equal(problemsOf({master_text:'x',target_platforms:['facebook'],media:{asset_id:'gone'},variants:{facebook:{post_type:'photo'}}}).length,1,'a missing media file is reported once');
assert.ok(problemsOf({master_text:'x',target_platforms:['facebook'],media:{asset_id:'v1'},variants:{facebook:{post_type:'video'}}},[],false)[0].includes('جارٍ تحميل'),'the library may still be loading');

// The same editor content always produces the same request, so a retry keeps its idempotency key.
const same=()=>JSON.stringify(build(snap({master_text:'x',target_platforms:['facebook'],media:{},variants:{facebook:{post_type:'text'}}}),[],true).request);
assert.equal(same(),same());

// The panel must not create its own Supabase client, patch window.fetch, or keep fields of its own.
assert.ok(!source.includes('createClient'),'panel must reuse the dashboard session');
assert.ok(!/window\.fetch\s*=/.test(source),'panel must not wrap window.fetch');
assert.ok(!/<(textarea|select|input)\b/.test(source),'the editor is the only place to write the post');
assert.ok(source.includes('const request = plan.request;'),'what was confirmed is what is sent');
assert.ok(source.includes('idempotency_key: pendingPublish.key'),'every request must carry its idempotency key');
assert.ok(source.includes("composer.requestApi('/api/v1/studio/publish-now'"),'requests go through the composer');
console.log('HT_STUDIO_LIVE_PUBLISH_DECISION_TESTS_OK');
})();
