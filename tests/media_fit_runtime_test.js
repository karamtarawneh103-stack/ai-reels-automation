const fs=require('fs');
const vm=require('vm');
const assert=require('assert');
const source=fs.readFileSync('control_api/static/js/studio_composer.js','utf8');
const start=source.indexOf('function ratioLabel(');
const end=source.indexOf('function renderMediaCard(',start);
assert.ok(start>=0&&end>start,'media fit helpers must exist');
const context=vm.createContext({Number,String,Math});
vm.runInContext(source.slice(start,end),context,{filename:'media-fit.js'});
const {ratioLabel,formatSeconds,mediaFactsLine,mediaFit}=context;
const plain=(value)=>JSON.parse(JSON.stringify(value));
const MB=1048576;

assert.equal(ratioLabel(1080,1920),'9:16');
assert.equal(ratioLabel(1920,1080),'16:9');
assert.equal(ratioLabel(1080,1350),'4:5');
assert.equal(ratioLabel(1000,1000),'1:1');
assert.equal(ratioLabel(2000,900),'2.22:1');
assert.equal(ratioLabel(0,10),'');
assert.equal(formatSeconds(15.46),'15.5 ث');
assert.equal(formatSeconds(120),'2:00 د');
assert.equal(formatSeconds(75.9),'1:15 د');

const reel={media_type:'video',mime_type:'video/mp4',size_bytes:5*MB,width:1080,height:1920,duration_sec:15.46,aspect_ratio:0.562};
assert.equal(mediaFactsLine(reel),'فيديو · 15.5 ث · 1080×1920 (9:16) · 5.00 MB');
assert.deepEqual(plain(mediaFit(reel)).map(item=>[item.label,item.ok]),[['YouTube',true],['Facebook',true],['Instagram Reel',true]]);

// The scheduled worker accepts a Reel only as MP4, 9:16 within 0.01, 3 to 90 seconds: each miss is named.
const reasons=(asset)=>plain(mediaFit(asset))[2];
assert.equal(reasons({...reel,aspect_ratio:0.57,width:1094,height:1920}).ok,true,'inside the tolerance');
assert.ok(reasons({...reel,aspect_ratio:0.58,width:1114,height:1920}).note.includes('والمطلوب 9:16'));
assert.ok(reasons({...reel,duration_sec:2.9}).note.includes('3 إلى 90'));
assert.equal(reasons({...reel,duration_sec:90}).ok,true);
assert.ok(reasons({...reel,duration_sec:90.5}).note.includes('3 إلى 90'));
const mov=reasons({...reel,mime_type:'video/quicktime',width:1920,height:1080,aspect_ratio:1.778,duration_sec:120});
assert.equal(mov.ok,false);
assert.equal(mov.label,'Instagram Reel المجدول');
for(const part of ['الصيغة المطلوبة MP4','النسبة 16:9 والمطلوب 9:16','المدة 2:00 د والمطلوب 3 إلى 90 ث'])assert.ok(mov.note.includes(part),part);

// Unmeasured video: no claim either way. Images: no duration, and YouTube needs a video.
const unmeasured={media_type:'video',mime_type:'video/mp4',size_bytes:MB,width:null,height:null,duration_sec:null,aspect_ratio:null};
assert.equal(reasons(unmeasured).ok,false);
assert.ok(reasons(unmeasured).note.includes('لم تُقَس'));
assert.equal(mediaFactsLine(unmeasured),'فيديو · 1.00 MB');
const photo={media_type:'image',mime_type:'image/jpeg',size_bytes:0.2*MB,width:1080,height:1350,duration_sec:null,aspect_ratio:0.8};
assert.equal(mediaFactsLine(photo),'صورة · 1080×1350 (4:5) · 0.20 MB');
assert.deepEqual(plain(mediaFit(photo)).map(item=>[item.label,item.ok]),[['YouTube',false],['Facebook',true],['Instagram',true]]);
console.log('HT_STUDIO_MEDIA_FIT_TESTS_OK');
