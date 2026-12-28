const fs=require('fs');
const vm=require('vm');
const assert=require('assert');
const source=fs.readFileSync('control_api/static/js/app.js','utf8');
const start=source.indexOf('async function fetchWithCurrentSession(');
const end=source.indexOf('async function loadYoutubeStats(');
assert.ok(start>0&&end>start,'the retry helper must sit before the figure loaders');

function harness({statuses,freshToken='fresh',epochAlive=()=>true}){
  const calls=[];
  const context={
    calls,
    fetch:async(url,options)=>{calls.push([url,options.headers.Authorization]);return {status:statuses[Math.min(calls.length-1,statuses.length-1)]}},
    window:{setTimeout:(fn)=>fn()},
    isCurrentAuthEpoch:epochAlive,
    client:{auth:{getSession:async()=>({data:{session:freshToken?{access_token:freshToken}:null}})}},
  };
  vm.runInNewContext(source.slice(start,end)+';this.run=fetchWithCurrentSession;',context);
  return context;
}

(async()=>{
  // A good answer is returned as it is: one request, the token it was given.
  let h=harness({statuses:[200]});
  assert.equal((await h.run('/api/v1/platform-stats','old',1)).status,200);
  assert.deepEqual(h.calls,[['/api/v1/platform-stats','Bearer old']]);

  // A rejected or briefly unavailable session check is asked once more, with the current session.
  for(const first of [401,502,503,504]){
    h=harness({statuses:[first,200]});
    assert.equal((await h.run('/api/v1/youtube/channel','old',1)).status,200);
    assert.deepEqual(h.calls,[['/api/v1/youtube/channel','Bearer old'],['/api/v1/youtube/channel','Bearer fresh']]);
  }

  // Only once: a second refusal is returned, not retried again.
  h=harness({statuses:[401,401]});
  assert.equal((await h.run('/x','old',1)).status,401);
  assert.equal(h.calls.length,2);

  // Other answers are not retried.
  for(const status of [403,404,422,500]){
    h=harness({statuses:[status,200]});
    assert.equal((await h.run('/x','old',1)).status,status);
    assert.equal(h.calls.length,1);
  }

  // No session, or a sign-out in between: nothing more is sent.
  h=harness({statuses:[401,200],freshToken:null});
  assert.equal((await h.run('/x','old',1)).status,401);
  assert.equal(h.calls.length,1);
  h=harness({statuses:[401,200],epochAlive:()=>false});
  assert.equal((await h.run('/x','old',1)).status,401);
  assert.equal(h.calls.length,1);

  console.log('HT_STUDIO_ACCOUNT_FIGURES_RUNTIME_TESTS_OK');
})().catch((error)=>{console.error(error);process.exit(1)});
