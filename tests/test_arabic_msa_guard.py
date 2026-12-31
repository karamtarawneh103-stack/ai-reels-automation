"""Unit & parity tests for Modern Standard Arabic (MSA) enforcement and anti-Egyptian dialect guard."""
from __future__ import annotations

import json
import subprocess
import unittest
from datetime import datetime, timezone
from pathlib import Path

from workers.generators.arabic_language_guard import (
    ALLOWED_EGYPTIAN_DIALECT_KEYS,
    MSA_EXACT_EXCLUSIONS,
    MSA_PROMPT_DIRECTIVE,
    STRICT_EGYPTIAN_MARKERS,
    ArabicLanguageQualityError,
    build_arabic_language_instruction,
    detect_egyptian_dialect_markers,
    is_egyptian_dialect_allowed,
    validate_arabic_msa_output,
)
from workers.generators.facebook_news_generator import (
    GeminiPermanentError,
    _facebook_voice_instructions,
    _validate_generated_posts,
)
from workers.generators.instagram_reels_generator import (
    ReelArtifactError,
    build_trend_reel_script_prompt,
    validate_trend_reel_script,
)
from workers.trends.radar import RadarTopic

ROOT = Path(__file__).resolve().parents[1]
RULES_JSON = ROOT / "control_api" / "static" / "data" / "arabic_msa_rules.json"
DRAFTS_SCREEN_JS = ROOT / "control_api" / "static" / "js" / "drafts_screen.js"


def _sample_topic() -> RadarTopic:
    return RadarTopic(
        topic_id="topic-msa-1",
        query="تحسن سرعة الإنترنت في الأردن",
        score=90,
        approx_traffic=5000,
        kind="tech",
        evidence=(
            {
                "title": "تحسن سرعة الإنترنت الثابت في المملكة",
                "source": "قناة المملكة",
                "url": "https://www.almamlakatv.com/news/1001",
            },
        ),
        sensitive=False,
    )


class TestArabicMsaGuard(unittest.TestCase):
    def test_accepts_clean_msa_with_balanced_tashkeel(self) -> None:
        text = (
            "أعلنت هيئةُ تنظيمِ قطاعِ الاتصالات عن تحسّنٍ ملحوظٍ في سرعة الإنترنت "
            "في مختلف المحافظات؛ فهل لاحظتم فرقاً واضحاً في جودة الاتصال اليوم؟"
        )
        result = validate_arabic_msa_output(text, check_excessive_tashkeel=True)
        self.assertTrue(result["ok"])
        self.assertEqual(result["egyptian_markers"], [])
        self.assertFalse(result["egyptian_allowed"])
        self.assertLessEqual(result["diacritics_ratio"], 0.55)

    def test_prevents_msa_false_positives(self) -> None:
        msa_sentences = [
            "تُعدّ هذه آيةً واضحةً على التقدم العلمي في دول العالم العربي.",
            "لا توجد أية مشكلة في تنفيذ هذا المشروع التقني الجديد.",
            "حصل الفيديو على أعلى نسبة مشاهدة بين عشاق التكنولوجيا.",
            "بصراحة، هذا يعني أن الفريق قوي ولديه حاجة حقيقية للتطوير الخالص.",
            "تعرّف عليه وعلى تفاصيل الخطة وإليه تُنسب النتائج الإيجابية.",
            "يُشرف المهندس إيهاب على مراجعة المحتوى المشترك قبل النشر.",
        ]
        for sentence in msa_sentences:
            with self.subTest(sentence=sentence):
                self.assertEqual(detect_egyptian_dialect_markers(sentence), [])
                res = validate_arabic_msa_output(sentence)
                self.assertTrue(res["ok"])

    def test_detects_common_egyptian_words_with_and_without_diacritics(self) -> None:
        samples = [
            ("عايز أقولك كده دلوقتي علشان تفهم", {"عايز", "كده", "دلوقتي", "علشان"}),
            ("الموضوع ده مش واضح عشان إيه؟ ليه كده؟", {"ده", "مش", "عشان", "إيه", "ليه", "كده"}),
            ("مَفِيش حاجة إِزَّاي بتاع المشروع دي", {"مفيش", "إزاي", "بتاع", "دي"}),
            ("لسه اللي بيحصل فين وإمتى هتلاقي الحل", {"لسه", "اللي", "فين", "وإمتى", "هتلاقي"}),
            ("احنا عاوزين نعرف انتوا برضو هتعملوا ايه", {"احنا", "عاوزين", "انتوا", "برضو", "هتعمل", "ايه"}),
        ]
        for text, expected_subset in samples:
            with self.subTest(text=text):
                markers = detect_egyptian_dialect_markers(text)
                self.assertTrue(markers, f"Expected Egyptian markers in: {text}")
                # Verify key markers were detected
                for token in expected_subset:
                    if token == "هتعمل":
                        continue
                    self.assertTrue(
                        any(token.replace("إ", "ا") == m.replace("إ", "ا") for m in markers),
                        f"Expected '{token}' in detected markers {markers} for: {text}",
                    )
                with self.assertRaises(ArabicLanguageQualityError):
                    validate_arabic_msa_output(text)

    def test_dialect_allowance_is_bound_strictly_to_egyptian_only(self) -> None:
        egyptian_text = "عايز أقولك ده مش منطقي عشان كده إيه الحل وليه دلوقتي؟"

        # Default (None / MSA): rejected
        with self.assertRaises(ArabicLanguageQualityError):
            validate_arabic_msa_output(egyptian_text)
        with self.assertRaises(ArabicLanguageQualityError):
            validate_arabic_msa_output(egyptian_text, allow_dialect="فصحى")

        # Jordanian / Levantine / Gulf MUST NOT disable Egyptian detection
        for non_egyptian in ("jordanian", "الأردنية", "اللهجة الأردنية", "levantine", "الشامية", "gulf", "الخليجية"):
            with self.subTest(non_egyptian=non_egyptian):
                self.assertFalse(is_egyptian_dialect_allowed(non_egyptian))
                with self.assertRaises(ArabicLanguageQualityError):
                    validate_arabic_msa_output(egyptian_text, allow_dialect=non_egyptian)

        # Explicit Egyptian dialect ONLY: allowed
        for egyptian_key in ("egyptian", "eg", "ar-EG", "مصري", "المصرية", "اللهجة المصرية"):
            with self.subTest(egyptian_key=egyptian_key):
                self.assertTrue(is_egyptian_dialect_allowed(egyptian_key))
                res = validate_arabic_msa_output(egyptian_text, allow_dialect=egyptian_key)
                self.assertTrue(res["ok"])
                self.assertTrue(res["egyptian_allowed"])

    def test_rejects_excessive_tashkeel_when_enabled(self) -> None:
        over_diacritized = "اَلْيَوْمَ نُقَدِّمُ لَكُمْ تَحْلِيلاً شَامِلاً جِدّاً لِكُلِّ التَّفَاصِيلِ"
        with self.assertRaises(ArabicLanguageQualityError) as ctx:
            validate_arabic_msa_output(over_diacritized, check_excessive_tashkeel=True, max_diacritics_ratio=0.45)
        self.assertEqual(ctx.exception.error_code, "arabic_tashkeel_excessive")

    def test_msa_prompt_directive_and_explicit_dialect_instruction(self) -> None:
        self.assertIn("العربية الفصحى", MSA_PROMPT_DIRECTIVE)
        self.assertIn("اللهجة المصرية", MSA_PROMPT_DIRECTIVE)
        self.assertIn("تشكيل", MSA_PROMPT_DIRECTIVE)

        reel_prompt = build_trend_reel_script_prompt(_sample_topic())
        self.assertIn("العربية الفصحى", reel_prompt)
        self.assertIn("اللهجة المصرية", reel_prompt)

        fb_prompt = _facebook_voice_instructions(2)
        self.assertIn("العربية الفصحى", fb_prompt)
        self.assertIn("اللهجة المصرية", fb_prompt)

        default_instr = build_arabic_language_instruction()
        self.assertEqual(default_instr, MSA_PROMPT_DIRECTIVE)

        explicit_instr = build_arabic_language_instruction("اللهجة الأردنية")
        self.assertIn("اللهجة الأردنية", explicit_instr)
        self.assertIn("ولا تنتقل إلى اللهجة المصرية", explicit_instr)

    def test_reel_validator_rejects_egyptian_even_when_jordanian_requested(self) -> None:
        topic = _sample_topic()
        bad_script = {
            "topic": topic.query,
            "tone": "funny",
            "hook": "إزاي سرعة الإنترنت بقت كده دلوقتي",
            "closing_question": "إيه رأيكم؟",
            "narration": "عايز أقولك إن سرعة الإنترنت في الأردن دلوقتي مش طبيعية عشان التحديثات الجديدة اللي حصلت في الشبكات الوطنية خلال الفترة الأخيرة. التقرير الرسمي الذي نقلته قناة المملكة عن هيئة تنظيم قطاع الاتصالات يوضح ارتفاع متوسط التحميل المنزلي بشكل ملحوظ في معظم المحافظات مع توسع شبكات الألياف الضوئية وتحسن جودة الاتصال اليومي للمستخدمين في العمل والدراسة. إيه رأيكم؟",
            "caption": "تفاصيل تحديث سرعة الإنترنت في الأردن.\nإيه رأيكم؟\nالمصدر: قناة المملكة",
            "hashtags": ["الأردن", "الإنترنت", "تقنية"],
            "scenes": [
                {"heading": "إزاي سرعة الإنترنت بقت كده دلوقتي", "body": "تفاصيل التحديث الجديد.", "search_query": "fiber internet router"},
                {"heading": "تحسن الأداء", "body": "سرعات أعلى للمستخدمين.", "search_query": "fast laptop office"},
                {"heading": "تغطية أوسع", "body": "توسيع الشبكة في المحافظات.", "search_query": "city network tower"},
                {"heading": "تجربة أفضل", "body": "استقرار واضح في الاتصال.", "search_query": "video call desk"},
                {"heading": "الخلاصة", "body": "النتائج مبشرة هذا العام.", "search_query": "amman skyline evening"},
            ],
        }
        with self.assertRaises(ReelArtifactError) as ctx1:
            validate_trend_reel_script(bad_script, topic)
        self.assertIn("trend_script_egyptian_dialect_detected", str(ctx1.exception))

        with self.assertRaises(ReelArtifactError) as ctx2:
            validate_trend_reel_script(bad_script, topic, allow_dialect="الأردنية")
        self.assertIn("trend_script_egyptian_dialect_detected", str(ctx2.exception))

    def test_facebook_validator_rejects_egyptian_dialect(self) -> None:
        payload = {
            "posts": [
                {
                    "title": "تحديث سرعة الإنترنت في المملكة",
                    "hook": "خبر تقني مهم اليوم",
                    "message": "عايز أقولكم إن سرعة الإنترنت مش طبيعية دلوقتي عشان التحديثات الجديدة وإيه رأيكم؟",
                    "closing_question": "إيه رأيكم؟",
                    "tone": "funny",
                    "style": "خبر بتعليق طريف",
                    "hashtags": ["الأردن", "الإنترنت"],
                    "source_url": "https://www.almamlakatv.com/news/1001",
                }
            ]
        }
        with self.assertRaises(GeminiPermanentError) as ctx:
            _validate_generated_posts(
                payload,
                expected_count=1,
                allowed_urls={"https://www.almamlakatv.com/news/1001"},
                require_saraya_domain=False,
            )
        self.assertIn("facebook_egyptian_dialect_detected", str(ctx.exception))

    def test_frontend_and_backend_rules_are_100_percent_unified(self) -> None:
        rules = json.loads(RULES_JSON.read_text(encoding="utf-8"))
        self.assertEqual(STRICT_EGYPTIAN_MARKERS, frozenset(rules["strict_egyptian_markers"]))
        self.assertEqual(MSA_EXACT_EXCLUSIONS, frozenset(rules["msa_exact_exclusions"]))
        self.assertEqual(ALLOWED_EGYPTIAN_DIALECT_KEYS, frozenset(rules["allowed_egyptian_dialect_keys"]))

        vectors = [
            "أعلنت الوزارة عن إطلاق مشروع رقمي جديد في دول المنطقة.",
            "هذه آية واضحة ولا توجد أية مشكلة عليه أو إليه.",
            "مش عارف عشان إيه وليه الموضوع ده ودي مشكلة دلوقتي.",
            "مَفِيش حل إزاي عايز كده لسه اللي حصل.",
        ]
        dialect_cases = ["", "فصحى", "jordanian", "الأردنية", "egyptian", "المصرية", "اللهجة المصرية"]

        node_script = r"""
const fs = require('fs');
const vm = require('vm');
const jsCode = fs.readFileSync(process.argv[1], 'utf8');
const vectors = JSON.parse(process.argv[2]);
const dialectCases = JSON.parse(process.argv[3]);

const sandbox = {
  window: {},
  document: {
    readyState: 'loading',
    addEventListener() {},
    getElementById() { return null; },
    querySelectorAll() { return []; },
    dispatchEvent() {},
  },
  CustomEvent: function(name, init) { this.type = name; this.detail = init?.detail; },
  console,
  Set,
  Array,
  Object,
  String,
  Number,
  Date,
  URL,
};
vm.runInNewContext(jsCode, sandbox);
const api = sandbox.window.HTStudioDraftsScreen;
const out = {
  markers: Array.from(api.EGYPTIAN_MARKERS).sort(),
  exclusions: Array.from(api.MSA_EXACT_EXCLUSIONS).sort(),
  allowedKeys: Array.from(api.ALLOWED_EGYPTIAN_DIALECT_KEYS).sort(),
  vectorResults: vectors.map((t) => api.detectEgyptianMarkers(t)),
  dialectResults: dialectCases.map((d) => api.isEgyptianDialectAllowed(d)),
};
process.stdout.write(JSON.stringify(out));
"""
        proc = subprocess.run(
            ["node", "-e", node_script, str(DRAFTS_SCREEN_JS), json.dumps(vectors), json.dumps(dialect_cases)],
            capture_output=True,
            text=True,
            check=True,
        )
        js_out = json.loads(proc.stdout)
        self.assertEqual(js_out["markers"], sorted(STRICT_EGYPTIAN_MARKERS))
        self.assertEqual(js_out["exclusions"], sorted(MSA_EXACT_EXCLUSIONS))
        self.assertEqual(js_out["allowedKeys"], sorted(ALLOWED_EGYPTIAN_DIALECT_KEYS))
        self.assertEqual(js_out["vectorResults"], [detect_egyptian_dialect_markers(v) for v in vectors])
        self.assertEqual(js_out["dialectResults"], [is_egyptian_dialect_allowed(d) for d in dialect_cases])


if __name__ == "__main__":
    unittest.main()
