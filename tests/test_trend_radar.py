import inspect
import socket
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

from workers.generators.facebook_news_generator import (
    FacebookNewsGenerator,
    SarayaArticle,
)
from workers.generators.factory import build_generation_handlers
from workers.generators.instagram_reels_generator import (
    InstagramReelsGenerator,
    ReelArtifactError,
    WikimediaVideoCandidate,
    validate_trend_reel_script,
)
from workers.trends import (
    JORDAN_CITIES,
    OPEN_METEO_ATTRIBUTION,
    GoogleTrendItem,
    GoogleTrendsClient,
    OpenMeteoWeatherClient,
    RadarTopic,
    TrendEvidence,
    TrendSourceError,
    WeatherSignal,
    build_radar,
    parse_google_trends_rss,
    parse_weather_signals,
    summarize_radar_topics,
)
from workers.trends.google_trends import USER_AGENT as TREND_RADAR_USER_AGENT
import workers.trends.weather as weather_module

OWNER = "00000000-0000-4000-8000-000000000001"
NOW = datetime(2026, 12, 29, 7, 5, tzinfo=ZoneInfo("Asia/Amman"))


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

        topics = build_radar(trends, weather_signals)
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
    def _schedules(self):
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
                    {"local_time": "10:00", "weekdays": list(range(7))},
                    {"local_time": "16:00", "weekdays": list(range(7))},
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
        ]

    def test_facebook_uses_top_two_non_sensitive_radar_topics_and_allows_evidence_urls(self):
        repo = FakeGeneratorRepository()
        gemini = FakeGeminiClient(
            responses=[
                {
                    "posts": [
                        {
                            "title": "الأرصاد تحذر من كتلة هوائية باردة غداً",
                            "message": "توقعت دائرة الأرصاد الجوية تأثر المملكة بكتلة هوائية باردة مصحوبة بأمطار غزيرة وانخفاض واضح في درجات الحرارة في مختلف المناطق الأردنية.\n\nالمصدر: قناة المملكة",
                            "source_url": "https://www.almamlakatv.com/news/weather-1",
                        },
                        {
                            "title": "الضمان يوضح موعد صرف رواتب التقاعد",
                            "message": "أعلنت المؤسسة العامة للضمان الاجتماعي أن صرف رواتب التقاعد سيتم في موعده المعتاد دون أي تأخير للمتقاعدين في مختلف المحافظات.\n\nالمصدر: عمون",
                            "source_url": "https://www.ammonnews.net/article/pension-1",
                        },
                    ]
                }
            ]
        )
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
            "_schedule_rows": self._schedules(),
        }
        result = generator.handle(OWNER, job)

        self.assertEqual(result["source_mode"], "trend_radar")
        self.assertEqual(result["generated_count"], 2)
        self.assertEqual(saraya.calls, 0)
        self.assertEqual(len(repo.saved_drafts), 2)
        self.assertEqual(len(result["radar_topics"]), 3)
        urls = [d["payload"]["variants"]["facebook"]["link_url"] for d in repo.saved_drafts]
        self.assertEqual(
            urls,
            [
                "https://www.almamlakatv.com/news/weather-1",
                "https://www.ammonnews.net/article/pension-1",
            ],
        )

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
                            "message": "تفاصيل موجزة عن التطورات الاقتصادية في الأردن وفق ما نشرته وكالة سرايا الإخبارية اليوم لمتابعة المستجدات المحلية في القطاعات الإنتاجية.\n\nالمصدر: سرايا",
                            "source_url": "https://www.sarayanews.com/article/1001",
                        },
                        {
                            "title": "خبر سرايا الثاني حول التعليم",
                            "message": "تفاصيل موجزة حول قرارات التعليم العالي الجديدة في الجامعات الأردنية وفق ما نشرته وكالة سرايا الإخبارية اليوم للفصل الدراسي القادم.\n\nالمصدر: سرايا",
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
            "_schedule_rows": self._schedules(),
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
        Path(destination).parent.mkdir(parents=True, exist_ok=True)
        Path(destination).write_bytes(b"fake-video-bytes")
        return str(destination)


class FakeVoiceGenerator:
    def generate(self, narration, output_path):
        Path(output_path).parent.mkdir(parents=True, exist_ok=True)
        Path(output_path).write_bytes(b"fake-audio-bytes" * 100)
        return str(output_path)


class FakeRenderer:
    def render(self, *, workdir, scenes, clip_paths, voiceover_path, music_path, output_path):
        Path(output_path).parent.mkdir(parents=True, exist_ok=True)
        Path(output_path).write_bytes(b"fake-mp4-bytes" * 10000)
        return {
            "duration_sec": 24.0,
            "width": 1080,
            "height": 1920,
            "video_codec": "h264",
            "audio_codec": "aac",
            "size_bytes": Path(output_path).stat().st_size,
        }


class InstagramTrendIntegrationTests(unittest.TestCase):
    def _valid_tashkeel_narration(self):
        return (
            "أَعْلَنَتْ دَائِرَةُ الْأَرْصَادِ الْجَوِّيَّةِ فِي الْأُرْدُنِّ تَأَثُّرَ الْمَمْلَكَةِ بِكُتْلَةٍ هَوَائِيَّةٍ بَارِدَةٍ "
            "تُؤَدِّي إِلَى انْخِفَاضٍ مَلْمُوسٍ عَلَى دَرَجَاتِ الْحَرَارَةِ وَهُطُولِ أَمْطَارٍ غَزِيرَةٍ فِي مُعْظَمِ الْمَنَاطِقِ. "
            "وَدَعَا الدِّفَاعُ الْمَدَنِيُّ الْمُوَاطِنِينَ إِلَى الِابْتِعَادِ عَنْ مَجَارِي السُّيُولِ وَالْأَوْدِيَةِ وَمُتَابَعَةِ النَّشَرَاتِ الرَّسْمِيَّةِ "
            "أَوَّلًا بِأَوَّلٍ لِضَمَانِ السَّلَامَةِ الْعَامَّةِ خِلَالَ سَاعَاتِ الْمُنْخَفَضِ الْجَوِّيِّ الْمُقْبِلَةِ فِي جَمِيعِ الْمُحَافَظَاتِ بِشَكْلٍ مُسْتَمِرٍّ."
        )

    def _valid_script_response(self):
        return {
            "topic": "كتلة هوائية باردة تؤثر على الأردن",
            "narration": self._valid_tashkeel_narration(),
            "caption": "الأرصاد الجوية توضح تفاصيل الكتلة الهوائية الباردة وتحذيرات الدفاع المدني للمواطنين.\n\nالمصدر: قناة المملكة",
            "hashtags": ["الأردن", "الطقس", "عمان", "طقس_الأردن"],
            "scenes": [
                {"heading": "كتلة هوائية باردة", "body": "الأرصاد الجوية تتوقع انخفاضاً ملموساً في درجات الحرارة.", "search_query": "rainy city street clouds"},
                {"heading": "أمطار غزيرة مرتقبة", "body": "هطول أمطار متوقعة في معظم محافظات المملكة.", "search_query": "heavy rain clouds sky"},
                {"heading": "تحذيرات الدفاع المدني", "body": "دعوات رسمية للابتعاد عن مجاري السيول والأودية.", "search_query": "storm clouds mountain road"},
                {"heading": "متابعة النشرات الرسمية", "body": "الجهات المختصة توصي بمتابعة تحديثات الطقس باستمرار.", "search_query": "weather forecast clouds timelapse"},
                {"heading": "السلامة العامة أولاً", "body": "الالتزام بالإرشادات الرسمية يحد من مخاطر الطقس.", "search_query": "amman jordan skyline clouds"},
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

    def test_validate_trend_reel_script_accepts_valid_and_rejects_ungrounded_numbers(self):
        topic = self._topic()
        valid = validate_trend_reel_script(self._valid_script_response(), topic)
        self.assertEqual(len(valid["scenes"]), 5)
        self.assertTrue(valid["caption"].endswith("المصدر: قناة المملكة"))

        bad = self._valid_script_response()
        bad["scenes"][0]["body"] = "الأرصاد تتوقع هطول 95 ملم في العاصمة."
        with self.assertRaises(ReelArtifactError) as caught:
            validate_trend_reel_script(bad, topic)
        self.assertEqual(caught.exception.error_code, "trend_script_ungrounded_numbers")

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
