"""Unit tests for Modern Standard Arabic (MSA) enforcement and anti-Egyptian dialect guard."""
from __future__ import annotations

import unittest

from workers.generators.arabic_language_guard import (
    ArabicLanguageQualityError,
    MSA_PROMPT_DIRECTIVE,
    arabic_diacritics_ratio,
    build_arabic_language_instruction,
    detect_egyptian_dialect_markers,
    validate_arabic_msa_output,
)
from workers.generators.facebook_news_generator import (
    FACEBOOK_POST_STYLES,
    _validate_generated_posts,
    build_facebook_news_prompt,
    build_facebook_trend_prompt,
)
from workers.generators.gemini_client import GeminiPermanentError
from workers.generators.instagram_reels_generator import (
    ReelArtifactError,
    build_trend_reel_script_prompt,
    validate_trend_reel_script,
)
from workers.trends.radar import RadarTopic


def _sample_topic() -> RadarTopic:
    return RadarTopic(
        topic_id="msa0000000001",
        query="تحديث خدمات النقل العام",
        score=4200,
        approx_traffic=150,
        kind="news",
        evidence=(
            {
                "title": "توسيع مسارات النقل العام في عمّان",
                "snippet": "أعلنت الأمانة عن إطلاق مسارات جديدة لتحسين زمن الرحلات اليومية.",
                "url": "https://example.jo/news/transit",
                "source": "وكالة محلية",
            },
        ),
        sensitive=False,
    )


def _valid_msa_reel_payload(*, narration: str | None = None, tone: str = "serious") -> dict:
    question = "ما رأيكم في هذه الخُطوة الجديدة؟"
    default_narration = (
        "أعلنت الجهاتُ المعنية عن إطلاق مسارات جديدة للنقل العام في العاصمة بهدف تقليص زمن الرحلات اليومية "
        "وتسهيل تنقّل المواطنين بين الأحياء الرئيسة بكفاءة أعلى. "
        "وتشمل الخُطة تحسين مواعيد الحافلات وتوفير معلومات واضحة للركاب حول المحطات القريبة، "
        "مما يقلل الازدحام المروري خلال ساعات الذروة الصباحية والمسائية ويمنح السكان خياراً عملياً وموثوقاً. "
        f"{question}"
    )
    text = narration or default_narration
    return {
        "topic": "تحديث خدمات النقل العام",
        "tone": tone,
        "hook": "مسارات جديدة للنقل العام",
        "narration": text,
        "closing_question": question,
        "caption": f"تحديثات مهمة في شبكة النقل العام.\n\n{question}\n\nالمصدر: وكالة محلية",
        "hashtags": ["النقل_العام", "الأردن", "خدمات"],
        "scenes": [
            {"heading": "مسارات جديدة للنقل العام", "body": "إطلاق مسارات إضافية لتقليص زمن التنقل.", "search_query": "city bus street"},
            {"heading": "تحسين المواعيد", "body": "جدول منتظم يخدم الأحياء الرئيسة يومياً.", "search_query": "bus stop passengers"},
            {"heading": "تقليل الازدحام", "body": "خيارات نقل عملية خلال ساعات الذروة.", "search_query": "city traffic road"},
            {"heading": "معلومات واضحة", "body": "بيانات دقيقة حول المحطات القريبة.", "search_query": "transit map sign"},
            {"heading": "تجربة أفضل", "body": "تنقّل مريح وموثوق للجميع.", "search_query": "commuters walking city"},
        ],
    }


class TestArabicMsaGuard(unittest.TestCase):
    def test_msa_prompt_directive_enforces_fusha_and_forbids_egyptian(self) -> None:
        self.assertIn("العربية الفصحى", MSA_PROMPT_DIRECTIVE)
        self.assertIn("اللهجة المصرية", MSA_PROMPT_DIRECTIVE)
        self.assertIn("تجنّب التشكيل المبالغ فيه", MSA_PROMPT_DIRECTIVE)

        reel_prompt = build_trend_reel_script_prompt(_sample_topic())
        self.assertIn("العربية الفصحى", reel_prompt)
        self.assertIn("اللهجة المصرية", reel_prompt)

        fb_prompt = build_facebook_trend_prompt([_sample_topic()])
        self.assertIn("العربية الفصحى", fb_prompt)
        self.assertIn("اللهجة المصرية", fb_prompt)

    def test_explicit_dialect_instruction_only_when_requested(self) -> None:
        default_inst = build_arabic_language_instruction()
        self.assertIn("العربية الفصحى", default_inst)

        custom_inst = build_arabic_language_instruction("اللهجة الأردنية")
        self.assertIn("اللهجة الأردنية", custom_inst)
        self.assertIn("اختيار المستخدم الصريح", custom_inst)

    def test_detects_egyptian_dialect_with_and_without_diacritics(self) -> None:
        text = "إحنا عَايِزِين نعرف دلوقتي إزاي نعمل كده عشان مفيش وقت."
        markers = detect_egyptian_dialect_markers(text)
        self.assertGreaterEqual(len(markers), 5)
        self.assertIn("عايزين", markers)
        self.assertIn("دلوقتي", markers)
        self.assertIn("عشان", markers)

    def test_accepts_clean_msa_with_balanced_tashkeel(self) -> None:
        msa_text = (
            "تُسهم الخُطوة الجديدة في تحسين جودة الخِدمة اليومية، "
            "مع الحفاظ على وُضوح الرسالة وسلاسة النُطق في التسجيل الصوتي."
        )
        result = validate_arabic_msa_output(msa_text, check_excessive_tashkeel=True)
        self.assertTrue(result["ok"])
        self.assertEqual(result["egyptian_markers"], [])
        self.assertLess(arabic_diacritics_ratio(msa_text), 0.35)

    def test_rejects_excessive_tashkeel_when_enabled(self) -> None:
        heavy = "هَذَا نَصٌّ مُشَكَّلٌ بِشَكْلٍ مُبَالَغٍ فِيهِ جِدًّا لِكُلِّ حَرْفٍ تَقْرِيبًا."
        with self.assertRaises(ArabicLanguageQualityError) as ctx:
            validate_arabic_msa_output(heavy, check_excessive_tashkeel=True, max_diacritics_ratio=0.45)
        self.assertEqual(ctx.exception.error_code, "arabic_tashkeel_excessive")

    def test_allows_dialect_only_when_explicitly_requested(self) -> None:
        egyptian = "إحنا عايزين نبدأ دلوقتي عشان الوقت."
        with self.assertRaises(ArabicLanguageQualityError):
            validate_arabic_msa_output(egyptian)
        allowed = validate_arabic_msa_output(egyptian, allow_dialect="egyptian")
        self.assertTrue(allowed["ok"])

    def test_reel_validator_rejects_unintended_egyptian_dialect(self) -> None:
        question = "ما رأيكم في هذه الخُطوة الجديدة؟"
        egyptian_narration = (
            "إحنا عايزين نتكلم النهاردة عشان الموضوع ده مهم جداً والناس دلوقتي بتسأل إزاي نروح الشغل "
            "مفيش وقت نضيعه في الزحمة ومش معقول نفضل كده كل يوم من غير حل واضح وسريع للمواصلات "
            "اللي كلنا بنستخدمها في الصباح والمساء وبتأثر على يومنا بالكامل بشكل مباشر. "
            f"{question}"
        )
        with self.assertRaises(ReelArtifactError) as ctx:
            validate_trend_reel_script(_valid_msa_reel_payload(narration=egyptian_narration), _sample_topic())
        self.assertEqual(ctx.exception.error_code, "trend_script_egyptian_dialect_detected")

    def test_reel_validator_accepts_clean_msa_narration(self) -> None:
        script = validate_trend_reel_script(_valid_msa_reel_payload(), _sample_topic())
        self.assertEqual(script["topic"], "تحديث خدمات النقل العام")
        self.assertIn("الخُطوة", script["narration"])

    def test_facebook_validator_rejects_unintended_egyptian_dialect(self) -> None:
        url = "https://example.jo/news/transit"
        question = "ما رأيكم في هذا التحديث؟"
        output = {
            "posts": [
                {
                    "title": "تحديث جديد في النقل العام",
                    "hook": "تحديث مهم للنقل العام",
                    "message": (
                        "إحنا عايزين نوضح للناس دلوقتي عشان مفيش لبس في المواعيد الجديدة "
                        "اللي أعلنت عنها الأمانة لتسهيل حركة التنقل اليومي. "
                        + question
                    ),
                    "closing_question": question,
                    "tone": "serious",
                    "style": FACEBOOK_POST_STYLES[0],
                    "hashtags": ["النقل_العام", "الأردن"],
                    "source_url": url,
                }
            ]
        }
        with self.assertRaises(GeminiPermanentError) as ctx:
            _validate_generated_posts(
                output,
                allowed_urls={url},
                require_saraya_domain=False,
                expected_count=1,
            )
        self.assertEqual(ctx.exception.error_code, "facebook_egyptian_dialect_detected")


if __name__ == "__main__":
    unittest.main()
