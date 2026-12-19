const fs=require('fs');
const vm=require('vm');
const assert=require('assert');
const app=fs.readFileSync('control_api/static/js/app.js','utf8');
const start=app.indexOf('const connectionStateLabels=');
const end=app.indexOf('function connectionMetaText',start);
assert.ok(start>=0&&end>start,'connection state mapping must exist');
const context=vm.createContext({Date,Number});
vm.runInContext(app.slice(start,end),context,{filename:'connection-state-mapping.js'});
const now=Date.now();
const fresh=new Date(now-30_000).toISOString();
const stale=new Date(now-16*60_000).toISOString();
const row=(overrides={})=>({connection_status:'connected',last_verified_at:fresh,last_error_code:null,token_expires_at:null,...overrides});
assert.equal(context.storedConnectionState(null),'disconnected');
assert.equal(context.storedConnectionState(row({connection_status:'revoked'})),'disconnected');
assert.equal(context.storedConnectionState(row({connection_status:'reauthorization_required'})),'needs_reconnect');
assert.equal(context.storedConnectionState(row()),'verified');
assert.equal(context.storedConnectionState(row({last_verified_at:stale})),'stale');
assert.equal(context.storedConnectionState(row({token_expires_at:new Date(now-20_000).toISOString()})),'needs_reconnect','expired tokens must require reconnect even when stored status says connected');
const metaStart=app.indexOf('function connectionMetaText(');
const metaEnd=app.indexOf('function setPlatformConnectionState(',metaStart);
assert.ok(metaStart>=0&&metaEnd>metaStart,'connection metadata text must exist');
vm.runInContext(app.slice(metaStart,metaEnd),context,{filename:'connection-meta-text.js'});
assert.match(context.connectionMetaText(row({last_verified_at:stale}),'stale'),/15/,'stale metadata must explain the 15-minute verification age');
assert.equal(context.storedConnectionState(row({last_error_code:'provider_permission_denied'})),'permission_missing');
assert.equal(context.storedConnectionState(row({last_error_code:'asset_not_found'})),'asset_unavailable');
assert.equal(context.storedConnectionState(row({token_expires_at:new Date(now+20_000).toISOString()})),'needs_reconnect');
assert.equal(context.storedConnectionState(row({last_error_code:'unrecognized_error'})),'stale');

const elements=new Map();
const makeElement=id=>({
  id,textContent:id==='connectFacebook'?'ربط الصفحة':'',
  hidden:id.startsWith('connect'),disabled:false,dataset:{},
  classList:{toggle(){}},
});
const getElement=id=>{if(!elements.has(id))elements.set(id,makeElement(id));return elements.get(id)};
const uiContext=vm.createContext({
  $:getElement,
  connectionStateLabels:{verified:'verified',stale:'stale',needs_reconnect:'needs_reconnect',permission_missing:'permission_missing',asset_unavailable:'asset_unavailable',temp_error:'temp_error',disconnected:'disconnected',pending:'pending'},
  document:{querySelectorAll:()=>[]},
  renderHomePlatformStatuses(){},
});
const uiStart=app.indexOf('function setPlatformConnectionState(');
const uiEnd=app.indexOf('function applyConnectionVerification(',uiStart);
assert.ok(uiStart>=0&&uiEnd>uiStart,'connection button state logic must exist');
vm.runInContext(app.slice(uiStart,uiEnd),uiContext,{filename:'connection-button-state.js'});
for(const state of ['needs_reconnect','stale','permission_missing','asset_unavailable','temp_error']){
  uiContext.setPlatformConnectionState('facebook',state,'');
  assert.equal(getElement('connectFacebook').hidden,false,`reconnect button must be visible for ${state}`);
  assert.equal(getElement('connectFacebook').textContent,'إعادة الربط');
}
uiContext.setPlatformConnectionState('facebook','disconnected','');
assert.equal(getElement('connectFacebook').hidden,false);
assert.equal(getElement('connectFacebook').textContent,'ربط الصفحة','disconnected keeps the original connect label');
for(const state of ['verified','pending']){
  uiContext.setPlatformConnectionState('facebook',state,'');
  assert.equal(getElement('connectFacebook').hidden,true,`connect button stays hidden for ${state}`);
}
console.log('HT_STUDIO_CONNECTION_STATE_AND_RECONNECT_UI_RUNTIME_TESTS_OK');
