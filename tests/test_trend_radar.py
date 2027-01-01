import inspect
import json
import socket
import tempfile
import unittest
from datetime import date, datetime, timezone
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

from workers.generators.facebook_news_generator import (
    CONTENT_VOICE_BOUNDARIES,
    FacebookNewsGenerator,
    SarayaArticle,
    build_facebook_news_prompt,
    build_facebook_trend_prompt,
    validate_hashtags,
)
from workers.generators.factory import build_generation_handlers
from workers.generators.gemini_client import GeminiPermanentError
from workers.generators.instagram_reels_generator import (
    InstagramReelsGenerator,
    ReelArtifactError,
    WikimediaVideoCandidate,
    build_trend_reel_script_prompt,
    download_wikimedia_only_scene_videos,
    generate_reel_artifact,
    validate_trend_reel_script,
)
from workers.trends import (
    JORDAN_CITIES,
    OCCASION_SCORE_BOOST,
    OCCASIONS_PATH,
    OPEN_METEO_ATTRIBUTION,
    GoogleTrendItem,
    GoogleTrendsClient,
    OpenMeteoWeatherClient,
    RadarTopic,
    TrendEvidence,
    TrendSourceError,
    WeatherSignal,
    active_occasions,
    apply_occasion_boost,
    build_radar,
    load_occasions,
    parse_google_trends_rss,
    parse_weather_signals,
    summarize_radar_topics,
)
from workers.trends.google_trends import USER_AGENT as TREND_RADAR_USER_AGENT
import workers.trends.weather as weather_module

OWNER = "00000000-0000-4000-8000-000000000001"
NOW = datetime(2026, 12, 29, 7, 5, tzinfo=ZoneInfo("Asia/Amman"))
EXPECTED_BOUNDARIES = (
    "السخرية من الموقف لا من شخص أو جهة أو عشيرة أو منطقة أو دين أو جنسية بالاسم. "
    "لا معلومة ولا رقم ولا اقتباس غير موجود في الأدلة. "
    "لا شتائم. "
    "لا موقف مع أو ضد قرار سياسي أو جهة رسمية. "
    "لا نصيحة مالية أو قانونية أو طبية."
)


SAMPLE_RSS = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:ht="https://trends.google.com/trending/rss">
  <channel>
    <title>Daily Search Trends</title>
    <item>
      <title>كتلة هوائية</title>
      <ht:approx_traffic>10000+</ht:approx_traffic>
      <pubDate>Tue, 29 Dec 2026 06:00:00 +0300</pubDate>
      <ht:news_item>
        <ht:news_item_title>الأرصاد تحذر من كتلة هوائية باردة تؤثر على المملكة غداً</ht:news_item_title>
        <ht:news_item_snippet>توقعت دائرة الأرصاد الجوية انخفاضاً ملموساً على درجات الحرارة وهطول أمطار غزيرة في معظم المناطق.</ht:news_item_snippet>
        <ht:news_item_url>https://www.almamlakatv.com/news/weather-cold-front</ht:news_item_url>
        <ht:news_item_source>قناة المملكة</ht:news_item_source>
      </ht:news_item>
      <ht:news_item>
        <ht:news_item_title>طقس العرب يوضح تفاصيل الكتلة الهوائية الباردة في الأردن</ht:news_item_title>
        <ht:news_item_snippet>تشمل الكتلة الهوائية أمطاراً ورياحاً نشطة على المرتفعات الجبلية العالية.</ht:news_item_snippet>
        <ht:news_item_url>https://www.arabiaweather.com/ar/content/cold-front</ht:news_item_url>
        <ht:news_item_source>طقس العرب</ht:news_item_source>
      </ht:news_item>
      <ht:news_item>
        <ht:news_item_title>عمون تنشر تحذيرات الدفاع المدني بشأن الحالة الجوية</ht:news_item_title>
        <ht:news_item_snippet>دعا الدفاع المدني المواطنين إلى الابتعاد عن مجاري السيول والأودية.</ht:news_item_snippet>
        <ht:news_item_url>https://www.ammonnews.net/article/900001</ht:news_item_url>
        <ht:news_item_source>عمون</ht:news_item_source>
      </ht:news_item>
      <ht:news_item>
        <ht:news_item_title>خبر رابع يجب استبعاده لأن الحد الأقصى ثلاثة</ht:news_item_title>
        <ht:news_item_snippet>تفاصيل إضافية.</ht:news_item_snippet>
        <ht:news_item_url>https://www.ammonnews.net/article/900004</ht:news_item_url>
        <ht:news_item_source>عمون</ht:news_item_source>
      </ht:news_item>
    </item>
    <item>
      <title>راتب التقاعد</title>
      <ht:approx_traffic>200+</ht:approx_traffic>
      <pubDate>Tue, 29 Dec 2026 05:30:00 +0300</pubDate>
      <ht:news_item>
        <ht:news_item_title>مؤسسة الضمان توضح موعد صرف رواتب التقاعد لشهر كانون الأول</ht:news_item_title>
        <ht:news_item_snippet>أعلنت المؤسسة العامة للضمان الاجتماعي صرف الرواتب التقاعدية في موعدها المعتاد.</ht:news_item_snippet>
        <ht:news_item_url>https://www.ammonnews.net/article/900002</ht:news_item_url>
        <ht:news_item_source>عمون</ht:news_item_source>
      </ht:news_item>
    </item>
    <item>
      <title>English Only Trend</title>
      <ht:approx_traffic>5000+</ht:approx_traffic>
      <pubDate>Tue, 29 Dec 2026 05:00:00 +0300</pubDate>
      <ht:news_item>
        <ht:news_item_title>Global English headline without Arabic</ht:news_item_title>
        <ht:news_item_snippet>English snippet only.</ht:news_item_snippet>
        <ht:news_item_url>https://example.com/english-only</ht:news_item_url>
        <ht:news_item_source>Example News</ht:news_item_source>
      </ht:news_item>
    </item>
  </channel>
</rss>
"""


class FakeStreamResponse:
    def __init__(self, status_code=200, chunks=None, json_payload=None, url=None):
        self.status_code = status_code
        self._chunks = list(chunks) if chunks is not None else [b""]
        self._json_payload = json_payload
        self.url = url
        self.headers = {}

    def iter_content(self, chunk_size=16384):
        for chunk in self._chunks:
            yield chunk

    def json(self):
        if isinstance(self._json_payload, Exception):
            raise self._json_payload
        return self._json_payload


class FakeHttpSession:
    def __init__(self, response=None, responses=None, error=None):
        self.response = response
        self.responses = list(responses) if responses is not None else None
        self.error = error
        self.calls = []

    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        if self.error:
            raise self.error
        if self.responses is not None:
            return self.responses.pop(0)
        return self.response


class GoogleTrendsClientTests(unittest.TestCase):
    def test_parses_rss_and_caps_news_items_to_three(self):
        session = FakeHttpSession(FakeStreamResponse(200, [SAMPLE_RSS.encode("utf-8")]))
        client = GoogleTrendsClient(session=session)
        items = client.fetch_trends()

        self.assertEqual(len(items), 3)
        self.assertEqual(items[0].title, "كتلة هوائية")
        self.assertEqual(items[0].approx_traffic, 10000)
        self.assertEqual(len(items[0].evidence), 3)
        self.assertEqual(items[0].evidence[0].source, "قناة المملكة")
        self.assertEqual(
            items[0].evidence[0].url,
            "https://www.almamlakatv.com/news/weather-cold-front",
        )

        self.assertEqual(len(session.calls), 1)
        url, kwargs = session.calls[0]
        self.assertEqual(url, "https://trends.google.com/trending/rss?geo=JO")
        self.assertFalse(kwargs["allow_redirects"])
        self.assertEqual(kwargs["timeout"], 20.0)
        self.assertEqual(kwargs["headers"]["User-Agent"], TREND_RADAR_USER_AGENT)

    def test_rejects_non_https_or_wrong_host(self):
        with self.assertRaises(ValueError):
            GoogleTrendsClient(url="http://trends.google.com/trending/rss?geo=JO")
        with self.assertRaises(ValueError):
            GoogleTrendsClient(url="https://evil.example.com/trending/rss?geo=JO")

    def test_rejects_redirects(self):
        session = FakeHttpSession(FakeStreamResponse(302, [b""]))
        client = GoogleTrendsClient(session=session)
        with self.assertRaises(TrendSourceError) as caught:
            client.fetch_trends()
        self.assertEqual(caught.exception.error_code, "trends_redirect_blocked")

    def test_rejects_oversized_response_above_512kb(self):
        big_chunk = b"a" * (512 * 1024 + 1)
        session = FakeHttpSession(FakeStreamResponse(200, [big_chunk]))
        client = GoogleTrendsClient(session=session)
        with self.assertRaises(TrendSourceError) as caught:
            client.fetch_trends()
        self.assertEqual(caught.exception.error_code, "trends_response_too_large")

    def test_rejects_doctype_and_entity_payloads(self):
        doctype_xml = b'<?xml version="1.0"?><!DOCTYPE foo><rss><channel></channel></rss>'
        with self.assertRaises(TrendSourceError) as caught:
            parse_google_trends_rss(doctype_xml)
        self.assertEqual(caught.exception.error_code, "trends_unsafe_xml_rejected")

        entity_xml = b'<?xml version="1.0"?><rss><!ENTITY xxe "bad"></rss>'
        with self.assertRaises(TrendSourceError) as caught2:
            parse_google_trends_rss(entity_xml)
        self.assertEqual(caught2.exception.error_code, "trends_unsafe_xml_rejected")


class OpenMeteoWeatherClientTests(unittest.TestCase):
    def _normal_city_payload(self):
        return {
            "daily": {
                "time": ["2026-12-29", "2026-12-30", "2026-12-31"],
                "weather_code": [1, 2, 3],
                "temperature_2m_max": [16.0, 17.0, 18.0],
                "temperature_2m_min": [6.0, 7.0, 8.0],
                "precipitation_sum": [0.0, 2.5, 5.0],
                "snowfall_sum": [0.0, 0.0, 0.0],
                "wind_gusts_10m_max": [25.0, 30.0, 35.0],
            }
        }

    def test_silent_on_normal_weather(self):
        payload = [self._normal_city_payload() for _ in JORDAN_CITIES]
        session = FakeHttpSession(FakeStreamResponse(200, json_payload=payload))
        client = OpenMeteoWeatherClient(session=session)
        signals = client.fetch_signals()
        self.assertEqual(signals, [])

        self.assertEqual(len(session.calls), 1)
        url, kwargs = session.calls[0]
        self.assertEqual(url, "https://api.open-meteo.com/v1/forecast")
        self.assertFalse(kwargs["allow_redirects"])
        self.assertEqual(kwargs["params"]["timezone"], "Asia/Amman")
        self.assertEqual(kwargs["params"]["forecast_days"], 3)
        self.assertEqual(len(kwargs["params"]["latitude"].split(",")), 5)

    def test_emits_signals_for_all_notable_events_with_attribution(self):
        payload = [
            {  # Amman: snow + frost
                "daily": {
                    "time": ["2026-12-29"],
                    "weather_code": [73],
                    "temperature_2m_max": [4.0],
                    "temperature_2m_min": [-1.5],
                    "precipitation_sum": [12.0],
                    "snowfall_sum": [4.2],
                    "wind_gusts_10m_max": [40.0],
                }
            },
            {  # Irbid: heavy rain
                "daily": {
                    "time": ["2026-12-29"],
                    "weather_code": [65],
                    "temperature_2m_max": [11.0],
                    "temperature_2m_min": [5.0],
                    "precipitation_sum": [24.5],
                    "snowfall_sum": [0.0],
                    "wind_gusts_10m_max": [35.0],
                }
            },
            {  # Zarqa: strong wind
                "daily": {
                    "time": ["2026-12-29"],
                    "weather_code": [3],
                    "temperature_2m_max": [14.0],
                    "temperature_2m_min": [6.0],
                    "precipitation_sum": [0.0],
                    "snowfall_sum": [0.0],
                    "wind_gusts_10m_max": [75.0],
                }
            },
            {  # Aqaba: heatwave
                "daily": {
                    "time": ["2026-12-29"],
                    "weather_code": [0],
                    "temperature_2m_max": [41.5],
                    "temperature_2m_min": [27.0],
                    "precipitation_sum": [0.0],
                    "snowfall_sum": [0.0],
                    "wind_gusts_10m_max": [20.0],
                }
            },
            self._normal_city_payload(),  # Karak: normal
        ]
        signals = parse_weather_signals(payload)
        events = {(s.city_en, event) for s in signals for event in s.events}
        self.assertIn(("Amman", "snow"), events)
        self.assertIn(("Amman", "frost"), events)
        self.assertIn(("Irbid", "heavy_rain"), events)
        self.assertIn(("Zarqa", "strong_wind"), events)
        self.assertIn(("Aqaba", "heatwave"), events)
        self.assertTrue(all(s.attribution == OPEN_METEO_ATTRIBUTION for s in signals))

    def test_source_includes_non_commercial_comment(self):
        source = inspect.getsource(weather_module)
        self.assertIn("non-commercial", source.lower())
        self.assertIn(OPEN_METEO_ATTRIBUTION, source)

    def test_rejects_non_open_meteo_url(self):
        with self.assertRaises(ValueError):
            OpenMeteoWeatherClient(url="https://example.com/v1/forecast")


class TrendRadarBuildTests(unittest.TestCase):
    def test_excludes_non_arabic_merges_similar_flags_sensitive_and_boosts_weather(self):
        trends = [
            GoogleTrendItem(
                title="كتلة هوائية باردة في الأردن",
                approx_traffic=10000,
                pub_date="Tue, 29 Dec 2026 06:00:00 +0300",
                evidence=(
                    TrendEvidence(
                        title="الأرصاد تحذر من كتلة هوائية باردة في الأردن",
                        snippet="انخفاض حاد على درجات الحرارة وأمطار غزيرة.",
                        url="https://www.almamlakatv.com/news/1",
                        source="قناة المملكة",
                    ),
                ),
            ),
            GoogleTrendItem(
                title="كتلة هوائية باردة الأردن",
                approx_traffic=1000,
                pub_date="Tue, 29 Dec 2026 06:05:00 +0300",
                evidence=(
                    TrendEvidence(
                        title="طقس العرب: تفاصيل الكتلة الهوائية الباردة",
                        snippet="أمطار ورياح نشطة على المرتفعات.",
                        url="https://www.arabiaweather.com/ar/content/1",
                        source="طقس العرب",
                    ),
                ),
            ),
            GoogleTrendItem(
                title="وفاة مواطن في حادث سير مروع",
                approx_traffic=50000,
                pub_date="Tue, 29 Dec 2026 06:10:00 +0300",
                evidence=(
                    TrendEvidence(
                        title="الأمن العام يعلن وفاة سائق إثر حادث سير على الطريق الصحراوي",
                        snippet="فتحت الجهات المختصة تحقيقاً في الحادث.",
                        url="https://www.ammonnews.net/article/999",
                        source="عمون",
                    ),
                ),
            ),
            GoogleTrendItem(
                title="English Only",
                approx_traffic=20000,
                pub_date="Tue, 29 Dec 2026 06:10:00 +0300",
                evidence=(
                    TrendEvidence(
                        title="English headline",
                        snippet="English snippet",
                        url="https://example.com/en",
                        source="Example",
                    ),
                ),
            ),
            GoogleTrendItem(
                title="ترند بلا أخبار",
                approx_traffic=5000,
                pub_date="Tue, 29 Dec 2026 06:10:00 +0300",
                evidence=(),
            ),
        ]
        weather_signals = [
            WeatherSignal(
                city_key="amman",
                city_en="Amman",
                city_ar="عمّان",
                date="2026-12-29",
                events=("snow",),
                summary_ar="تنبيه جوي في عمّان بتاريخ 2026-12-29: تساقط ثلوج (4.2 سم)",
                metrics={"snowfall_sum": 4.2, "temperature_2m_min": -1.0},
            )
        ]

        topics = build_radar(trends, weather_signals, today=date(2026, 12, 29))
        self.assertEqual(len(topics), 2)

        weather_topic = next(t for t in topics if t.kind == "weather")
        sensitive_topic = next(t for t in topics if t.sensitive)
        self.assertEqual(weather_topic.approx_traffic, 11000)
        self.assertFalse(weather_topic.sensitive)
        self.assertGreaterEqual(len(weather_topic.evidence), 2)
        self.assertEqual(weather_topic.attribution, OPEN_METEO_ATTRIBUTION)
        self.assertTrue(sensitive_topic.sensitive)
        self.assertEqual(len(weather_topic.topic_id), 16)

        summary = summarize_radar_topics(topics)
        self.assertEqual(len(summary), 2)
        self.assertIn("topic_id", summary[0])
        self.assertIn("sensitive", summary[0])


class OccasionsCalendarTests(unittest.TestCase):
    def test_occasions_json_contains_exact_three_fixed_date_examples(self):
        raw = json.loads(OCCASIONS_PATH.read_text(encoding="utf-8"))
        self.assertEqual(len(raw), 3)
        dates = [(item["start_date"], item["end_date"]) for item in raw]
        self.assertEqual(dates, [("01-01", "01-01"), ("05-01", "05-01"), ("05-25", "05-25")])
        for item in raw:
            self.assertTrue(item["name"])
            self.assertIsInstance(item["keywords"], list)
            self.assertTrue(item["keywords"])

    def test_apply_occasion_boost_raises_matching_topic_score_only_on_active_date(self):
        occasions = load_occasions()
        self.assertEqual(len(active_occasions(date(2026, 5, 25), occasions)), 1)
        self.assertEqual(active_occasions(date(2026, 7, 10), occasions), [])

        independence_topic = RadarTopic(
            topic_id="1111111111111111",
            query="احتفالات عيد الاستقلال",
            score=500,
            approx_traffic=500,
            kind="news",
            evidence=(
                {
                    "title": "الأردن يحتفل بعيد الاستقلال اليوم",
                    "snippet": "فعاليات وطنية في مختلف المحافظات.",
                    "url": "https://www.almamlakatv.com/news/ind",
                    "source": "قناة المملكة",
                },
            ),
            sensitive=False,
        )
        other_topic = RadarTopic(
            topic_id="2222222222222222",
            query="أسعار الخضار",
            score=1000,
            approx_traffic=1000,
            kind="news",
            evidence=(
                {
                    "title": "نشرة أسعار الخضار المركزية",
                    "snippet": "استقرار في أسعار السوق المركزي.",
                    "url": "https://www.ammonnews.net/article/veg",
                    "source": "عمون",
                },
            ),
            sensitive=False,
        )

        boosted = apply_occasion_boost([other_topic, independence_topic], today=date(2026, 5, 25))
        self.assertEqual(boosted[0].topic_id, independence_topic.topic_id)
        self.assertEqual(boosted[0].score, 500 + OCCASION_SCORE_BOOST)
        self.assertEqual(boosted[1].score, 1000)

        unboosted = apply_occasion_boost([other_topic, independence_topic], today=date(2026, 7, 10))
        self.assertEqual(unboosted[0].topic_id, other_topic.topic_id)
        self.assertEqual(unboosted[1].score, 500)


class FakeGeneratorRepository:
    def __init__(self, *, drafts=None, history=None):
        self.drafts = list(drafts or [])
        self.history = list(history or [])
        self.saved_drafts = []

    def list_drafts(self, owner_user_id):
        return [dict(row) for row in self.drafts]

    def list_content_history(self, owner_user_id, limit=500):
        return [dict(row) for row in self.history]

    def save_draft(self, owner_user_id, draft):
        self.saved_drafts.append(dict(draft))
        self.drafts.append(dict(draft))
        return dict(draft)

    def upload_media_asset(self, owner_user_id, local_path, *, original_filename="generated-reel.mp4", duration_sec, width, height):
        import uuid
        asset_id = str(uuid.uuid4())
        return {
            "id": asset_id,
            "asset_id": asset_id,
            "owner_user_id": owner_user_id,
            "storage_path": f"{owner_user_id}/{asset_id}.mp4",
            "original_filename": original_filename,
            "media_type": "video",
            "mime_type": "video/mp4",
            "size_bytes": Path(local_path).stat().st_size,
            "status": "ready",
            "metadata": {"properties": {"width": int(width), "height": int(height), "duration_sec": float(duration_sec)}},
        }

    def delete_media_asset(self, owner_user_id, asset_id, *, storage_path=None):
        return None


class FakeGeminiClient:
    def __init__(self, responses=None, error=None):
        self.responses = list(responses or [])
        self.error = error
        self.calls = []

    def generate_json(self, **kwargs):
        self.calls.append(kwargs)
        if self.error:
            raise self.error
        return self.responses.pop(0)


class FakeTrendRadar:
    def __init__(self, topics=None, error=None):
        self.topics = list(topics or [])
        self.error = error
        self.calls = 0

    def fetch_topics(self):
        self.calls += 1
        if self.error:
            raise self.error
        return list(self.topics)


class FakeSarayaFetcher:
    def __init__(self, articles=None):
        self.articles = list(articles or [])
        self.calls = 0

    def fetch_recent_articles(self, limit=12):
        self.calls += 1
        return list(self.articles)[:limit]


class FacebookTrendIntegrationTests(unittest.TestCase):
    def _schedules(self, times=("10:00", "16:00")):
        return [
            {
                "id": "sched-fb-1",
                "owner_user_id": OWNER,
                "target_key": "facebook_news_publish",
                "enabled": True,
                "execution_mode": "live",
                "require_approval": True,
                "timezone": "Asia/Amman",
                "schedule_slots": [
                    {"local_time": t, "weekdays": list(range(7))}
                    for t in times
                ],
            }
        ]

    def _radar_topics(self):
        return [
            RadarTopic(
                topic_id="aaaaaaaaaaaaaaaa",
                query="جريمة قتل في منطقة",
                score=50000,
                approx_traffic=50000,
                kind="news",
                evidence=(
                    {
                        "title": "تحقيق في جريمة قتل",
                        "snippet": "الأمن يفتح تحقيقاً.",
                        "url": "https://www.ammonnews.net/article/crime",
                        "source": "عمون",
                    },
                ),
                sensitive=True,
            ),
            RadarTopic(
                topic_id="bbbbbbbbbbbbbbbb",
                query="كتلة هوائية",
                score=12000,
                approx_traffic=10000,
                kind="weather",
                evidence=(
                    {
                        "title": "الأرصاد تحذر من كتلة هوائية باردة",
                        "snippet": "أمطار غزيرة وانخفاض ملموس في درجات الحرارة.",
                        "url": "https://www.almamlakatv.com/news/weather-1",
                        "source": "قناة المملكة",
                    },
                ),
                sensitive=False,
            ),
            RadarTopic(
                topic_id="cccccccccccccccc",
                query="راتب التقاعد",
                score=500,
                approx_traffic=200,
                kind="news",
                evidence=(
                    {
                        "title": "الضمان يعلن موعد صرف رواتب التقاعد",
                        "snippet": "صرف الرواتب التقاعدية في موعدها المعتاد.",
                        "url": "https://www.ammonnews.net/article/pension-1",
                        "source": "عمون",
                    },
                ),
                sensitive=False,
            ),
            RadarTopic(
                topic_id="eeeeeeeeeeeeeeee",
                query="عطلة المدارس",
                score=400,
                approx_traffic=150,
                kind="news",
                evidence=(
                    {
                        "title": "التربية توضح دوام المدارس خلال المنخفض",
                        "snippet": "متابعة الحالة الجوية بالتنسيق مع مديريات التربية.",
                        "url": "https://www.almamlakatv.com/news/schools-1",
                        "source": "قناة المملكة",
                    },
                ),
                sensitive=False,
            ),
        ]

    def _valid_fb_posts(self, count=2):
        posts = [
            {
                "title": "الأرصاد تحذر من كتلة هوائية باردة غداً",
                "hook": "كتلة هوائية باردة جاية علينا بكرا",
                "message": "عند قراءة نشرة الأرصاد اليوم يبدو أن المدفأة ستعود للعمل بقوة، لأن المملكة على موعد مع كتلة هوائية باردة وأمطار غزيرة وانخفاض واضح في درجات الحرارة. هل جهزتم المعطف الشتوي أم ما زلتم تنتظرون؟",
                "closing_question": "هل جهزتم المعطف الشتوي أم ما زلتم تنتظرون؟",
                "tone": "funny",
                "style": "خبر بتعليق طريف",
                "hashtags": ["كتلة_هوائية", "الأردن", "الطقس", "شتاء"],
                "source_url": "https://www.almamlakatv.com/news/weather-1",
            },
            {
                "title": "الضمان يوضح موعد صرف رواتب التقاعد",
                "hook": "راتب التقاعد بموعده المعتاد هالشهر",
                "message": "خبر مريح اليوم من الضمان الاجتماعي، صرف رواتب التقاعد رح يكون بموعده المعتاد بدون أي تأخير للمتقاعدين بكل المحافظات. أول إشي بتعملوه يوم ينزل الراتب شو هو؟",
                "closing_question": "أول إشي بتعملوه يوم ينزل الراتب شو هو؟",
                "tone": "funny",
                "style": "سؤال اليوم عن الترند",
                "hashtags": ["راتب_التقاعد", "الأردن", "الضمان"],
                "source_url": "https://www.ammonnews.net/article/pension-1",
            },
            {
                "title": "التربية توضح متابعة دوام المدارس",
                "hook": "عطلة المدارس بمتابعة مستمرة اليوم",
                "message": "معلومة سريعة للأهالي: وزارة التربية بتابع الحالة الجوية مع المديريات أولاً بأول بخصوص دوام المدارس خلال المنخفض. هل بتتابعوا القرارات الرسمية من الصبح؟",
                "closing_question": "هل بتتابعوا القرارات الرسمية من الصبح؟",
                "tone": "serious",
                "style": "معلومة مفيدة قصيرة",
                "hashtags": ["عطلة_المدارس", "الأردن", "التربية"],
                "source_url": "https://www.almamlakatv.com/news/schools-1",
            },
        ]
        return posts[:count]

    def test_facebook_uses_top_non_sensitive_radar_topics_and_allows_evidence_urls(self):
        repo = FakeGeneratorRepository()
        gemini = FakeGeminiClient(responses=[{"posts": self._valid_fb_posts(2)}])
        saraya = FakeSarayaFetcher()
        radar = FakeTrendRadar(topics=self._radar_topics())

        generator = FacebookNewsGenerator(
            repository=repo,
            gemini_client=gemini,
            source_fetcher=saraya,
            trend_radar=radar,
        )
        job = {
            "id": "job-fb-trend-1",
            "owner_user_id": OWNER,
            "target_key": "facebook_news_generate",
            "attempts": 1,
            "scheduled_for": NOW.astimezone(timezone.utc).isoformat(),
            "_schedule_rows": self._schedules(("10:00", "16:00")),
        }
        result = generator.handle(OWNER, job)

        self.assertEqual(result["source_mode"], "trend_radar")
        self.assertEqual(result["generated_count"], 2)
        self.assertEqual(saraya.calls, 0)
        self.assertEqual(len(repo.saved_drafts), 2)
        self.assertEqual(len(result["radar_topics"]), 4)
        urls = [d["payload"]["variants"]["facebook"]["link_url"] for d in repo.saved_drafts]
        self.assertEqual(
            urls,
            [
                "https://www.almamlakatv.com/news/weather-1",
                "https://www.ammonnews.net/article/pension-1",
            ],
        )

    def test_facebook_generates_three_posts_for_three_daily_slots(self):
        repo = FakeGeneratorRepository()
        gemini = FakeGeminiClient(responses=[{"posts": self._valid_fb_posts(3)}])
        saraya = FakeSarayaFetcher()
        radar = FakeTrendRadar(topics=self._radar_topics())

        generator = FacebookNewsGenerator(
            repository=repo,
            gemini_client=gemini,
            source_fetcher=saraya,
            trend_radar=radar,
        )
        job = {
            "id": "job-fb-trend-3slots",
            "owner_user_id": OWNER,
            "target_key": "facebook_news_generate",
            "attempts": 1,
            "scheduled_for": NOW.astimezone(timezone.utc).isoformat(),
            "_schedule_rows": self._schedules(("09:00", "17:00", "21:00")),
        }
        result = generator.handle(OWNER, job)
        self.assertEqual(result["generated_count"], 3)
        self.assertEqual(len(repo.saved_drafts), 3)
        self.assertEqual(
            [d["payload"]["scheduled_for"] for d in repo.saved_drafts],
            [
                "2026-12-29T09:00:00+03:00",
                "2026-12-29T17:00:00+03:00",
                "2026-12-29T21:00:00+03:00",
            ],
        )

    def test_facebook_keeps_both_posts_when_a_style_repeats(self):
        posts = self._valid_fb_posts(2)
        posts[1]["style"] = posts[0]["style"]
        repo = FakeGeneratorRepository()
        gemini = FakeGeminiClient(responses=[{"posts": posts}])
        generator = FacebookNewsGenerator(
            repository=repo,
            gemini_client=gemini,
            source_fetcher=FakeSarayaFetcher(),
            trend_radar=FakeTrendRadar(topics=self._radar_topics()),
        )
        job = {
            "id": "job-fb-dup-style",
            "owner_user_id": OWNER,
            "target_key": "facebook_news_generate",
            "attempts": 1,
            "scheduled_for": NOW.astimezone(timezone.utc).isoformat(),
            "_schedule_rows": self._schedules(("10:00", "16:00")),
        }
        # A repeated style is a variety preference, not a reason to lose a correct post.
        result = generator.handle(OWNER, job)
        self.assertEqual(result["generated_count"], 2)
        self.assertNotIn("post_error_codes", result)
        self.assertEqual(len(repo.drafts), 2)

    def test_facebook_drops_only_the_post_with_an_invalid_tone(self):
        posts = self._valid_fb_posts(2)
        posts[0]["tone"] = "sarcastic"
        repo = FakeGeneratorRepository()
        gemini = FakeGeminiClient(responses=[{"posts": posts}])
        generator = FacebookNewsGenerator(
            repository=repo,
            gemini_client=gemini,
            source_fetcher=FakeSarayaFetcher(),
            trend_radar=FakeTrendRadar(topics=self._radar_topics()),
        )
        job = {
            "id": "job-fb-bad-tone",
            "owner_user_id": OWNER,
            "target_key": "facebook_news_generate",
            "attempts": 1,
            "scheduled_for": NOW.astimezone(timezone.utc).isoformat(),
            "_schedule_rows": self._schedules(("10:00", "16:00")),
        }
        result = generator.handle(OWNER, job)
        self.assertEqual(result["generated_count"], 1)
        self.assertEqual(result["post_error_codes"], ["facebook_tone_invalid"])
        self.assertEqual(len(repo.drafts), 1)

    def test_facebook_falls_back_to_saraya_when_radar_fails(self):
        repo = FakeGeneratorRepository()
        long_body_1 = "تفاصيل موسعة حول التطورات الاقتصادية في المملكة الأردنية الهاشمية والقرارات التنظيمية الجديدة الصادرة عن الجهات الرسمية لدعم القطاعات الإنتاجية والاستثمار المحلي خلال المرحلة المقبلة بشكل مستمر."
        long_body_2 = "تفاصيل موسعة حول قرارات التعليم العالي الجديدة في الجامعات الأردنية الرسمية والخاصة والخطط الأكاديمية المعتمدة للفصل الدراسي القادم بهدف تحسين جودة البرامج الجامعية."
        saraya_articles = [
            SarayaArticle(
                title="خبر سرايا الأول حول الاقتصاد الأردني",
                url="https://www.sarayanews.com/article/1001",
                summary=long_body_1,
                body=long_body_1,
            ),
            SarayaArticle(
                title="خبر سرايا الثاني حول التعليم العالي",
                url="https://www.sarayanews.com/article/1002",
                summary=long_body_2,
                body=long_body_2,
            ),
        ]
        gemini = FakeGeminiClient(
            responses=[
                {
                    "posts": [
                        {
                            "title": "خبر سرايا الأول حول الاقتصاد",
                            "hook": "تطورات اقتصادية جديدة في الأردن اليوم",
                            "message": "اليوم وأنا بقرأ تفاصيل التطورات الاقتصادية في الأردن حسب وكالة سرايا، الموضوع بيفتح باب تساؤلات كثيرة حول دعم القطاعات الإنتاجية. شو أكثر قطاع بتشوفوا إنه بحاجة دعم؟",
                            "closing_question": "شو أكثر قطاع بتشوفوا إنه بحاجة دعم؟",
                            "tone": "funny",
                            "style": "خبر بتعليق طريف",
                            "hashtags": ["الاقتصاد_الأردني", "الأردن", "أخبار"],
                            "source_url": "https://www.sarayanews.com/article/1001",
                        },
                        {
                            "title": "خبر سرايا الثاني حول التعليم",
                            "hook": "قرارات جديدة للتعليم العالي والجامعات",
                            "message": "معلومة سريعة للطلاب والأهالي: الجامعات الأردنية اعتمدت خططاً أكاديمية جديدة للفصل القادم بهدف تحسين جودة البرامج الجامعية حسب وكالة سرايا. جاهزين للفصل الجديد؟",
                            "closing_question": "جاهزين للفصل الجديد؟",
                            "tone": "serious",
                            "style": "معلومة مفيدة قصيرة",
                            "hashtags": ["التعليم_العالي", "الأردن", "الجامعات"],
                            "source_url": "https://www.sarayanews.com/article/1002",
                        },
                    ]
                }
            ]
        )
        saraya = FakeSarayaFetcher(articles=saraya_articles)
        radar = FakeTrendRadar(error=RuntimeError("network down"))

        generator = FacebookNewsGenerator(
            repository=repo,
            gemini_client=gemini,
            source_fetcher=saraya,
            trend_radar=radar,
        )
        job = {
            "id": "job-fb-fallback-1",
            "owner_user_id": OWNER,
            "target_key": "facebook_news_generate",
            "attempts": 1,
            "scheduled_for": NOW.astimezone(timezone.utc).isoformat(),
            "_schedule_rows": self._schedules(("10:00", "16:00")),
        }
        result = generator.handle(OWNER, job)
        self.assertEqual(result["source_mode"], "saraya")
        self.assertEqual(saraya.calls, 1)
        self.assertEqual(len(repo.saved_drafts), 2)


class FakeWikimediaClient:
    def __init__(self):
        self._counter = 0

    def search_videos(self, query, limit=10):
        self._counter += 1
        idx = self._counter
        return [
            WikimediaVideoCandidate(
                title=f"File:Amman_clip_{idx}.webm",
                source_page_url=f"https://commons.wikimedia.org/wiki/File:Amman_clip_{idx}.webm",
                download_url=f"https://upload.wikimedia.org/wikipedia/commons/a/ab/Amman_clip_{idx}.webm",
                mime_type="video/webm",
                size_bytes=512000,
                license_short_name="CC BY 4.0",
                license_url="https://creativecommons.org/licenses/by/4.0/",
                artist="Jordan Contributor",
                credit="Own work",
                description="Jordan weather clip",
            )
        ]

    def download_video(self, candidate, destination):
        Path(destination).write_bytes(b"fake-video-bytes")
        return str(destination)


class FakeVoiceGenerator:
    def generate(self, narration, output_path):
        Path(output_path).write_bytes(b"fake-audio-bytes" * 100)
        return str(output_path)


class FakeRenderer:
    def render(self, *, workdir, scenes, clip_paths, voiceover_path, music_path, output_path):
        Path(output_path).write_bytes(b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom" + b"\x00" * 140_000)
        return {
            "duration_sec": 24.0,
            "width": 1080,
            "height": 1920,
            "video_codec": "h264",
            "audio_codec": "aac",
            "size_bytes": Path(output_path).stat().st_size,
        }


class InstagramTrendIntegrationTests(unittest.TestCase):
    def _colloquial_narration_without_full_tashkeel(self):
        return (
            "كتلة هوائية باردة جاية علينا بكرا بالأردن، وأنا أول ما قرأت نشرة الأرصاد حسيت إنه الصوبة رح ترجع تشتغل من أول وجديد. "
            "الدائرة حذرت من انخفاض واضح بدرجات الحرارة وأمطار غزيرة بمعظم المناطق، والدفاع المدني نبه نبتعد عن مجاري السيول والأودية. "
            "يعني غداً الأجواء ليست للمشاوير، بل أجواء شاي وميرمية في البيت. هل أنتم مستعدون للبرد أم ما زلتم بالملابس الخفيفة؟"
        )

    def _valid_script_response(self):
        return {
            "topic": "كتلة هوائية باردة تؤثر على الأردن",
            "tone": "funny",
            "hook": "كتلة هوائية باردة جاية علينا بكرا",
            "closing_question": "هل أنتم مستعدون للبرد أم ما زلتم بالملابس الخفيفة؟",
            "narration": self._colloquial_narration_without_full_tashkeel(),
            "caption": "الأرصاد حذرت من كتلة هوائية باردة وأمطار غزيرة على معظم المناطق.\nهل أنتم مستعدون للبرد أم ما زلتم بالملابس الخفيفة؟\nالمصدر: قناة المملكة",
            "hashtags": ["كتلة_هوائية", "الأردن", "الطقس", "عمان", "طقس_الأردن"],
            "scenes": [
                {"heading": "كتلة هوائية باردة جاية علينا بكرا", "body": "الأرصاد الجوية تتوقع انخفاضاً ملموساً في درجات الحرارة.", "search_query": "rainy city street clouds"},
                {"heading": "أمطار غزيرة مرتقبة", "body": "هطول أمطار متوقعة في معظم محافظات المملكة.", "search_query": "heavy rain clouds sky"},
                {"heading": "تحذيرات الدفاع المدني", "body": "دعوات رسمية للابتعاد عن مجاري السيول والأودية.", "search_query": "storm clouds mountain road"},
                {"heading": "متابعة النشرات الرسمية", "body": "الجهات المختصة توصي بمتابعة تحديثات الطقس باستمرار.", "search_query": "weather forecast clouds timelapse"},
                {"heading": "جو شاي بالبيت", "body": "الالتزام بالإرشادات الرسمية يحد من مخاطر الطقس.", "search_query": "amman jordan skyline clouds"},
            ],
        }

    def _topic(self):
        return RadarTopic(
            topic_id="dddddddddddddddd",
            query="كتلة هوائية",
            score=12000,
            approx_traffic=10000,
            kind="weather",
            evidence=(
                {
                    "title": "الأرصاد تحذر من كتلة هوائية باردة تؤثر على المملكة",
                    "snippet": "انخفاض ملموس على درجات الحرارة وهطول أمطار غزيرة وتحذيرات من الدفاع المدني.",
                    "url": "https://www.almamlakatv.com/news/weather-cold-front",
                    "source": "قناة المملكة",
                },
            ),
            sensitive=False,
        )

    def test_prompts_contain_fixed_boundaries_verbatim(self):
        topic = self._topic()
        reel_prompt = build_trend_reel_script_prompt(topic)
        fb_trend_prompt = build_facebook_trend_prompt([topic])
        fb_news_prompt = build_facebook_news_prompt(
            [
                SarayaArticle(
                    title="خبر تجريبي",
                    url="https://www.sarayanews.com/article/1",
                    summary="ملخص",
                    body="تفاصيل " * 20,
                )
            ]
        )
        self.assertEqual(CONTENT_VOICE_BOUNDARIES, EXPECTED_BOUNDARIES)
        for prompt in (reel_prompt, fb_trend_prompt, fb_news_prompt):
            self.assertIn(EXPECTED_BOUNDARIES, prompt)
            self.assertNotIn("محايد تماماً", prompt)
            self.assertNotIn("لا رأي", prompt)

    def test_validate_trend_reel_script_accepts_colloquial_without_tashkeel_and_rejects_bad_fields(self):
        topic = self._topic()
        valid = validate_trend_reel_script(self._valid_script_response(), topic)
        self.assertEqual(len(valid["scenes"]), 5)
        self.assertEqual(valid["tone"], "funny")
        self.assertEqual(valid["hook"], valid["scenes"][0]["heading"])
        self.assertTrue(valid["caption"].endswith("المصدر: قناة المملكة"))

        # Reject invalid tone (only funny / serious allowed)
        bad_tone = self._valid_script_response()
        bad_tone["tone"] = "neutral"
        with self.assertRaises(ReelArtifactError) as caught_tone:
            validate_trend_reel_script(bad_tone, topic)
        self.assertEqual(caught_tone.exception.error_code, "trend_script_tone_invalid")

        # Reject ungrounded numbers
        bad_num = self._valid_script_response()
        bad_num["scenes"][0]["body"] = "الأرصاد تتوقع هطول 95 ملم في العاصمة."
        with self.assertRaises(ReelArtifactError) as caught_num:
            validate_trend_reel_script(bad_num, topic)
        self.assertEqual(caught_num.exception.error_code, "trend_script_ungrounded_numbers")

        # Reject hook > 8 words
        bad_hook = self._valid_script_response()
        long_hook = "كلمة واحد اثنين ثلاثة أربعة خمسة ستة سبعة ثمانية تسعة"
        bad_hook["hook"] = long_hook
        bad_hook["scenes"][0]["heading"] = long_hook
        with self.assertRaises(ReelArtifactError) as caught_hook:
            validate_trend_reel_script(bad_hook, topic)
        self.assertEqual(caught_hook.exception.error_code, "trend_script_hook_invalid")

        # Reject hook != scenes[0].heading
        mismatch_hook = self._valid_script_response()
        mismatch_hook["scenes"][0]["heading"] = "عنوان مختلف تماماً"
        with self.assertRaises(ReelArtifactError) as caught_mismatch:
            validate_trend_reel_script(mismatch_hook, topic)
        self.assertEqual(caught_mismatch.exception.error_code, "trend_script_hook_scene_mismatch")

    def test_colloquial_trend_script_without_full_tashkeel_passes_generate_reel_artifact(self):
        topic = self._topic()
        trend_script = validate_trend_reel_script(self._valid_script_response(), topic)
        with tempfile.TemporaryDirectory() as tmpdir:
            video_assets = download_wikimedia_only_scene_videos(
                trend_script["scenes"],
                tmpdir,
                FakeWikimediaClient(),
            )
            artifact = generate_reel_artifact(
                workdir=tmpdir,
                script=trend_script,
                video_assets=video_assets,
                voice_generator=FakeVoiceGenerator(),
                renderer=FakeRenderer(),
            )
            self.assertEqual(artifact["script_id"], trend_script["script_id"])
            self.assertTrue(Path(artifact["video_path"]).is_file())

        # Non-trend (offline bank) script without full tashkeel still fails at 0.55 threshold
        offline_no_tashkeel = dict(trend_script)
        offline_no_tashkeel["script_id"] = "offline-test-01"
        with tempfile.TemporaryDirectory() as tmpdir:
            video_assets = download_wikimedia_only_scene_videos(
                offline_no_tashkeel["scenes"],
                tmpdir,
                FakeWikimediaClient(),
            )
            with self.assertRaises(ReelArtifactError) as caught:
                generate_reel_artifact(
                    workdir=tmpdir,
                    script=offline_no_tashkeel,
                    video_assets=video_assets,
                    voice_generator=FakeVoiceGenerator(),
                    renderer=FakeRenderer(),
                )
            self.assertEqual(caught.exception.error_code, "reel_arabic_tashkeel_insufficient")

    def test_hashtags_validation_max_five_no_duplicates_no_spaces(self):
        # Valid 5 hashtags
        cleaned = validate_hashtags(["كتلة_هوائية", "الأردن", "الطقس", "عمان", "شتاء"])
        self.assertEqual(len(cleaned), 5)

        # > 5 rejected
        with self.assertRaises(GeminiPermanentError) as c1:
            validate_hashtags(["أ", "ب", "ج", "د", "هـ", "و"])
        self.assertEqual(c1.exception.error_code, "facebook_hashtags_too_many")

        # Duplicate rejected
        with self.assertRaises(GeminiPermanentError) as c2:
            validate_hashtags(["الأردن", "الاردن"])
        self.assertEqual(c2.exception.error_code, "facebook_hashtags_duplicate")

        # Whitespace inside tag rejected
        with self.assertRaises(GeminiPermanentError) as c3:
            validate_hashtags(["كتلة هوائية", "الأردن"])
        self.assertEqual(c3.exception.error_code, "facebook_hashtags_whitespace")

        # Instagram validator rejects > 5 hashtags as well
        bad_ig = self._valid_script_response()
        bad_ig["hashtags"] = ["كتلة_هوائية", "الأردن", "الطقس", "عمان", "شتاء", "أمطار"]
        with self.assertRaises(ReelArtifactError) as c4:
            validate_trend_reel_script(bad_ig, self._topic())
        self.assertEqual(c4.exception.error_code, "trend_script_hashtags_too_many")

    def test_instagram_uses_trend_script_and_fills_shortfall_from_offline_bank(self):
        schedules = [
            {
                "id": "sched-ig-1",
                "owner_user_id": OWNER,
                "target_key": "instagram_reels_publish",
                "enabled": True,
                "execution_mode": "live",
                "require_approval": True,
                "timezone": "Asia/Amman",
                "schedule_slots": [
                    {"local_time": "12:00", "weekdays": list(range(7))},
                    {"local_time": "17:00", "weekdays": list(range(7))},
                    {"local_time": "21:00", "weekdays": list(range(7))},
                ],
            }
        ]
        repo = FakeGeneratorRepository()
        gemini = FakeGeminiClient(responses=[self._valid_script_response()])
        radar = FakeTrendRadar(topics=[self._topic()])

        with tempfile.TemporaryDirectory() as tmpdir:
            generator = InstagramReelsGenerator(
                repository=repo,
                wikimedia_client=FakeWikimediaClient(),
                voice_generator=FakeVoiceGenerator(),
                renderer=FakeRenderer(),
                workdir_root=tmpdir,
                gemini_client=gemini,
                trend_radar=radar,
            )
            job = {
                "id": "job-ig-trend-1",
                "owner_user_id": OWNER,
                "target_key": "instagram_reels_generate",
                "attempts": 1,
                "scheduled_for": NOW.astimezone(timezone.utc).isoformat(),
                "_schedule_rows": schedules,
            }
            result = generator.handle(OWNER, job)

        self.assertEqual(result["generated_count"], 3)
        self.assertEqual(result["trend_script_count"], 1)
        self.assertEqual(len(result["radar_topics"]), 1)
        self.assertEqual(len(repo.saved_drafts), 3)


class FactoryAndGuardTests(unittest.TestCase):
    def test_factory_constructs_with_zero_network_calls(self):
        repo = FakeGeneratorRepository()
        with mock.patch.object(socket, "socket", side_effect=AssertionError("network blocked")):
            handlers = build_generation_handlers(repo, OWNER)
        self.assertIn("facebook_news_generate", handlers)
        self.assertIn("instagram_reels_generate", handlers)

    def test_no_forbidden_provider_names_in_generators_or_trends(self):
        forbidden = ("agnes", "pixabay", "pexels", "youtube")
        root = Path(__file__).resolve().parents[1] / "workers"
        for sub in ("generators", "trends"):
            folder = root / sub
            if not folder.exists():
                continue
            for py_file in folder.glob("*.py"):
                text = py_file.read_text(encoding="utf-8").lower()
                for token in forbidden:
                    self.assertNotIn(token, text, f"Forbidden token {token!r} found in {py_file}")


if __name__ == "__main__":
    unittest.main()
