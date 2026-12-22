const fs=require('fs');
const vm=require('vm');
const assert=require('assert');
const source=fs.readFileSync('control_api/static/js/studio_live_publish.js','utf8');
const start=source.indexOf('const NOTHING_SENT_CODES');
const end=source.indexOf('// end of publish decision helpers',start);
assert.ok(start>=0&&end>start,'publish decision helpers must exist');
const context=vm.createContext({Number,String,Set});
vm.runInContext(source.slice(start,end),context,{filename:'live-publish-decisions.js'});
const classify=context.classifyPublishFailure,reserve=context.reserveIdempotencyKey;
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

// The card must not create its own Supabase client, patch window.fetch, or pre-select platforms.
assert.ok(!source.includes('createClient'),'card must reuse the dashboard session');
assert.ok(!/window\.fetch\s*=/.test(source),'card must not wrap window.fetch');
assert.ok(!/id="htPub(YT|FB|IG)"\s+checked/.test(source),'platforms must start unselected');
assert.ok(source.includes('idempotency_key: pendingPublish.key'),'every request must carry its idempotency key');
assert.ok(source.includes("composer.requestApi('/api/v1/studio/publish-now'"),'requests go through the composer');
console.log('HT_STUDIO_LIVE_PUBLISH_DECISION_TESTS_OK');
