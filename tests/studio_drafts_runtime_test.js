const fs = require('fs');
const vm = require('vm');
const assert = require('assert');
const store = new Map();
const context = {
  window: { crypto: { randomUUID: () => '00000000-0000-4000-8000-000000000099' } },
  crypto: { randomUUID: () => '00000000-0000-4000-8000-000000000099' },
  localStorage: {
    getItem: key => store.has(key) ? store.get(key) : null,
    setItem: (key, value) => store.set(key, value),
  },
  URL,
  Date,
  Math,
  Set,
  JSON,
  Error,
};
vm.runInNewContext(fs.readFileSync('control_api/static/js/studio_drafts.js', 'utf8'), context);
const drafts = context.window.HTStudioDrafts;
drafts.setOwner('owner-a');
const draft = {
  id: '00000000-0000-4000-8000-000000000001',
  title: 'Uploaded media draft',
  asset_url: '',
  payload: {
    master_text: 'A real draft',
    target_platforms: ['instagram'],
    scheduled_for: null,
    media: {
      media_type: 'video',
      asset_id: '00000000-0000-4000-8000-000000000002',
      mime_type: 'video/mp4',
      size_mb: 2.5,
      duration_sec: 10,
      aspect_ratio: 1.777,
      has_public_url: false,
      item_count: null,
    },
    variants: { instagram: { caption: 'caption', post_type: 'reel', hashtags: [], has_cover: false } },
  },
};
const saved = drafts.save(draft);
assert.strictEqual(saved.payload.media.asset_id, draft.payload.media.asset_id);
assert.strictEqual(drafts.list()[0].payload.media.asset_id, draft.payload.media.asset_id);
const exported = JSON.parse(drafts.exportJson());
drafts.setOwner('owner-b');
assert.deepStrictEqual(drafts.list(), []);
drafts.importJson(JSON.stringify(exported));
assert.strictEqual(drafts.list()[0].payload.media.asset_id, draft.payload.media.asset_id);
const invalid = { ...exported, drafts: [{ ...exported.drafts[0], payload: { ...exported.drafts[0].payload, media: { ...exported.drafts[0].payload.media, asset_id: 'not-a-uuid' } } }] };
assert.throws(() => drafts.importJson(JSON.stringify(invalid)), /معرّف ملف الوسائط غير صالح/);
console.log('HT_STUDIO_DRAFT_MEDIA_ASSET_ID_PERSISTENCE_TESTS_OK');
