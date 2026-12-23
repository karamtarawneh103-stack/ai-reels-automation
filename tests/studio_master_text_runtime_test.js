const fs=require('fs');
const vm=require('vm');
const assert=require('assert');
const source=fs.readFileSync('control_api/static/js/studio_composer.js','utf8');
const start=source.indexOf('function derivedTitle(){');
const end=source.indexOf('function announceChange(){',start);
assert.ok(start>=0&&end>start,'master text helpers must exist');
const ids=['studioDraftTitle','studioMasterText','studioYoutubeTitle','studioYoutubeDescription','studioFacebookMessage','studioInstagramCaption','studioMasterCount','studioMasterLimitNote'];
const nodes=Object.fromEntries(ids.map(id=>[id,{value:'',textContent:'',hidden:true}]));
const prelude="let lastMasterText='';const mirroredFields=[['studioYoutubeDescription',5000],['studioFacebookMessage',20000],['studioInstagramCaption',2200]];"
 +"const $=id=>nodes[id]||null;function value(id){return $(id)?$(id).value.trim():''}";
const context=vm.createContext({nodes,String});
vm.runInContext(prelude+source.slice(start,end)+';this.api={derivedTitle,syncMasterText,setBaseline(v){lastMasterText=v}}',context,{filename:'studio-master-text.js'});
const {derivedTitle,syncMasterText,setBaseline}=context.api;
const copies=()=>['studioYoutubeDescription','studioFacebookMessage','studioInstagramCaption'].map(id=>nodes[id].value);
const type=text=>{nodes.studioMasterText.value=text;syncMasterText()};

// Empty platform copies follow the master text as it is typed.
type('نص واحد');assert.deepEqual(copies(),['نص واحد','نص واحد','نص واحد']);
assert.equal(nodes.studioMasterCount.textContent,'7');
type('نص واحد معدّل');assert.deepEqual(copies(),['نص واحد معدّل','نص واحد معدّل','نص واحد معدّل']);

// A copy the owner edited is independent; the others keep following.
nodes.studioFacebookMessage.value='نص خاص';
type('نص ثالث');assert.deepEqual(copies(),['نص ثالث','نص خاص','نص ثالث']);

// A cleared copy follows again.
nodes.studioFacebookMessage.value='';
type('نص رابع');assert.deepEqual(copies(),['نص رابع','نص رابع','نص رابع']);

// Text beyond Instagram's 2,200 characters is never pushed into the caption, and the note shows.
const long='س'.repeat(2201);
type(long);
assert.equal(nodes.studioInstagramCaption.value,'نص رابع');
assert.equal(nodes.studioYoutubeDescription.value,long);
assert.equal(nodes.studioMasterLimitNote.hidden,false);
type('قصير');assert.equal(nodes.studioMasterLimitNote.hidden,true);
assert.equal(nodes.studioInstagramCaption.value,'نص رابع','a copy that fell behind stays as the owner last saw it');

// Loading a draft whose copies equal its master text links them again.
['studioYoutubeDescription','studioFacebookMessage','studioInstagramCaption'].forEach(id=>nodes[id].value='محفوظ');
nodes.studioMasterText.value='محفوظ';setBaseline('محفوظ');
type('محفوظ ومحدّث');assert.deepEqual(copies(),['محفوظ ومحدّث','محفوظ ومحدّث','محفوظ ومحدّث']);

// Drafts saved without a title get a readable one from their first line.
nodes.studioMasterText.value='السطر الأول\nسطر ثانٍ';assert.equal(derivedTitle(),'السطر الأول');
nodes.studioYoutubeTitle.value='عنوان الفيديو';assert.equal(derivedTitle(),'عنوان الفيديو');
nodes.studioYoutubeTitle.value='';nodes.studioMasterText.value='ك'.repeat(120);
assert.equal(derivedTitle().length,80);assert.ok(derivedTitle().endsWith('…'));
nodes.studioMasterText.value='';['studioYoutubeDescription','studioFacebookMessage','studioInstagramCaption'].forEach(id=>nodes[id].value='');
assert.equal(derivedTitle(),'');
assert.ok(source.includes("title:value('studioDraftTitle')||derivedTitle()"),'explicit titles must win over derived ones');
console.log('HT_STUDIO_MASTER_TEXT_RUNTIME_TESTS_OK');
