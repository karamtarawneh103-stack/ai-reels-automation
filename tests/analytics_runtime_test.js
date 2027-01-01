const fs = require('fs');
const vm = require('vm');
const assert = require('assert');
const source = fs.readFileSync('control_api/static/js/studio_analytics.js', 'utf8');
const window = {};
const document = {
  readyState: 'complete',
  getElementById: () => null,
  addEventListener() {},
  querySelectorAll: () => [],
  querySelector: () => null,
};
vm.runInContext(
  source,
  vm.createContext({ window, document, Intl, Number, Math, String, Array, Boolean, Date, Map, encodeURIComponent }),
  { filename: 'studio_analytics.js' },
);
const A = window.HTStudioAnalytics;
assert.ok(A, 'the screen must expose its pure helpers');
const plain = (value) => JSON.parse(JSON.stringify(value));

// Figures: exact below 10,000, compact above; a signed net with a real minus sign.
assert.equal(A.formatCount(1284), '1,284');
assert.equal(A.formatCount('x'), '—');
assert.equal(A.compactCount(9999), '9,999');
assert.equal(A.compactCount(12940), '12.9K');
assert.equal(A.compactCount(4200000), '4.2M');
assert.equal(A.signedCount(17), '+17');
assert.equal(A.signedCount(-4), '−4');
assert.equal(A.signedCount(0), '0');
assert.equal(A.formatRate(2.5), '2.5');
assert.equal(A.formatRate(12.34), '12.3');
assert.equal(A.formatRate(null), '—');
assert.equal(A.formatRate(0), '0');
assert.equal(A.formatRate(undefined), '—');

const video = (id, views, rate, title) => ({
  video_id: id,
  title: title || '',
  views,
  enough_data: rate !== null,
  subscribers_per_1000_views: rate,
});
const videos = [
  video('big', 4000, 2, 'الأكثر مشاهدة'),
  video('tiny', 99, null),
  video('best', 500, 12, 'الأفضل'),
  video('mid', 1000, 5),
  video('quiet', 20, null),
  video('tie', 900, 5),
];
const before = plain(videos);

// Rated videos first, best rate on top, ties by views; the rest by views. The input is left alone.
assert.deepEqual(
  A.orderVideos(videos).map((item) => item.video_id),
  ['best', 'mid', 'tie', 'big', 'tiny', 'quiet'],
);
assert.deepEqual(plain(videos), before);
assert.deepEqual(A.orderVideos(null), []);

// Bar length against the best rate; nothing for a video without a rate.
assert.equal(A.rateShare(videos[2], 12), 1);
assert.equal(A.rateShare(videos[0], 12), 2 / 12);
assert.equal(A.rateShare(videos[1], 12), 0);
assert.equal(A.rateShare(videos[0], 0), 0);
assert.equal(A.rateShare(video('over', 500, 30), 12), 1);

// The lead sentence names the best video, and the most-viewed one when it is another video.
const report = { videos, ranking_ready: true, minimum_views_for_rate: 100, minimum_videos_for_ranking: 3 };
const lead = A.leadFinding(report);
assert.equal(lead.ready, true);
assert.equal(
  lead.text,
  'الأعلى جلباً للمشتركين: «الأفضل». معدل المشتركين الجدد لكل 1000 مشاهدة: 12. الأكثر مشاهدة «الأكثر مشاهدة» معدله 2.',
);
const same = A.leadFinding({ ...report, videos: [video('a', 900, 9, 'أ'), video('b', 500, 4), video('c', 300, 1)] });
assert.equal(same.text, 'الأعلى جلباً للمشتركين: «أ». معدل المشتركين الجدد لكل 1000 مشاهدة: 9.');
assert.ok(
  A.leadFinding({ ...report, videos: [video('n', 900, 9), video('b', 500, 4), video('c', 300, 1)] }).text.includes(
    '«مقطع بلا عنوان متاح»',
  ),
);

// Too little data is said plainly, with what is missing.
const thin = A.leadFinding({ ...report, ranking_ready: false, videos: [video('a', 500, 4), video('b', 20, null)] });
assert.equal(thin.ready, false);
assert.equal(
  thin.text,
  'لا تكفي بيانات الفترة للمقارنة بين المقاطع. المطلوب: 3 مقاطع على الأقل، لكل منها 100 مشاهدة فأكثر. المتوفر: 1.',
);
assert.deepEqual(plain(A.leadFinding({ ...report, videos: [] })), {
  ready: false,
  text: 'لا مشاهدات مسجلة للمقاطع في هذه الفترة.',
});

// Each platform state gets its own plain sentence and, where it helps, the way to Accounts.
const message = (platform, state) => plain(A.platformMessage(platform, state));
assert.deepEqual(message('youtube', { status: 'not_connected' }), {
  text: 'لا يوجد حساب YouTube مرتبط. اربطه من «الحسابات».',
  accounts: true,
});
assert.deepEqual(
  message('facebook', { status: 'needs_permission', missing: ['read_insights'], grant_via: 'meta_app' }),
  {
    text: 'الحساب مرتبط، لكن إحصاءات صفحة Facebook غير متاحة: صلاحية read_insights غير مفعّلة في تطبيق Meta، وإعادة الربط لا تضيفها.',
    accounts: false,
  },
);
const instagram = message('instagram', {
  status: 'needs_permission',
  missing: ['instagram_manage_insights'],
  grant_via: 'login_configuration',
});
assert.equal(instagram.accounts, false, 'reconnecting alone would not grant an Instagram permission');
assert.ok(instagram.text.includes('instagram_manage_insights') && instagram.text.includes('لوحة تطبيق Meta'));
assert.ok(
  message('youtube', {
    status: 'needs_permission',
    missing: ['https://www.googleapis.com/auth/yt-analytics.readonly'],
    grant_via: 'reconnect',
  }).text.includes('(yt-analytics.readonly)'),
);
assert.deepEqual(message('youtube', { status: 'reconnect_required' }), {
  text: 'انتهت صلاحية اتصال YouTube وتعذر تجديده. أعد ربط الحساب من «الحسابات».',
  accounts: true,
});
assert.deepEqual(message('instagram', { status: 'not_built' }), {
  text: 'صلاحية الإحصاءات ممنوحة. أرقام Instagram تُضاف إلى هذه الصفحة في خطوة لاحقة.',
  accounts: false,
});
assert.deepEqual(message('youtube', { status: 'unavailable', error_code: 'youtube_analytics_failed' }), {
  text: 'تعذر جلب أرقام YouTube الآن. أعد المحاولة بعد قليل.',
  accounts: false,
});
assert.deepEqual(message('facebook', undefined), {
  text: 'تعذر جلب أرقام Facebook الآن. أعد المحاولة بعد قليل.',
  accounts: false,
});

// A refusal that is not about the owner's permission must not send her to reconnect the account.
const setup = message('youtube', { status: 'setup_required', setup: 'youtube_analytics_api' });
assert.equal(setup.accounts, false);
assert.ok(
  setup.text.includes('YouTube Analytics API') &&
    setup.text.includes('Google Cloud Console') &&
    setup.text.includes('Enable'),
);
const denied = message('youtube', { status: 'unavailable', error_code: 'youtube_analytics_denied' });
assert.equal(denied.accounts, false);
assert.ok(denied.text.includes('403') && !denied.text.includes('أعد ربط'));

console.log('HT_STUDIO_ANALYTICS_RUNTIME_TESTS_OK');
