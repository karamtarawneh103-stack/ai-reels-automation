import unittest
from unittest.mock import Mock, patch

import sys
from pathlib import Path

# The single-pipeline modules now live in legacy/; keep importing them by their original names.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "legacy"))

import ai_content_generator as generator


class GeminiFallbackTests(unittest.TestCase):
    def test_candidates_keep_primary_first_and_deduplicate(self):
        with patch.object(generator, "MODEL", "gemini-primary"), patch.dict(
            "os.environ",
            {"GEMINI_FALLBACK_MODELS": "gemini-lite, gemini-secondary,gemini-lite"},
        ):
            self.assertEqual(
                generator.gemini_model_candidates(),
                ["gemini-primary", "gemini-lite", "gemini-secondary"],
            )

    @patch.object(generator, "post_gemini_with_retry")
    def test_falls_back_after_transient_primary_failure(self, post):
        fallback_response = Mock(name="fallback-response")
        post.side_effect = [
            RuntimeError("Gemini failed: HTTP 503: overloaded"),
            fallback_response,
        ]
        with patch.object(generator, "gemini_model_candidates",
                          return_value=["gemini-primary", "gemini-lite"]):
            result = generator.post_gemini_with_fallback("key", {"contents": []})
        self.assertIs(result, fallback_response)
        self.assertEqual(
            [call.kwargs["model"] for call in post.call_args_list],
            ["gemini-primary", "gemini-lite"],
        )

    @patch.object(generator, "post_gemini_with_retry")
    def test_does_not_fallback_for_non_transient_error(self, post):
        post.side_effect = RuntimeError("Gemini failed: HTTP 400: invalid request")
        with patch.object(generator, "gemini_model_candidates",
                          return_value=["gemini-primary", "gemini-lite"]):
            with self.assertRaisesRegex(RuntimeError, "HTTP 400"):
                generator.post_gemini_with_fallback("key", {"contents": []})
        post.assert_called_once()

    @patch.object(generator, "post_gemini_with_retry")
    def test_raises_after_all_models_fail(self, post):
        post.side_effect = RuntimeError("Gemini failed: HTTP 503: overloaded")
        with patch.object(generator, "gemini_model_candidates",
                          return_value=["gemini-primary", "gemini-lite"]):
            with self.assertRaisesRegex(RuntimeError, "HTTP 503"):
                generator.post_gemini_with_fallback("key", {"contents": []})
        self.assertEqual(post.call_count, 2)


    @patch.object(generator, "post_gemini_with_retry")
    def test_skips_model_that_already_returned_max_tokens(self, post):
        response = Mock(name="fallback-response")
        post.return_value = response
        with patch.object(generator, "gemini_model_candidates",
                          return_value=["gemini-primary", "gemini-lite"]):
            result = generator.post_gemini_with_fallback(
                "key", {"contents": []}, excluded_models={"gemini-primary"}
            )
        self.assertIs(result, response)
        self.assertEqual(post.call_args.kwargs["model"], "gemini-lite")
        self.assertEqual(response.gemini_model, "gemini-lite")

    @patch.object(generator, "post_gemini_with_fallback")
    def test_generation_uses_low_thinking_and_switches_after_max_tokens(self, post):
        script = (
            "اِحْمِ بَيَانَاتِكَ بِكَلِمَةِ مُرُورٍ قَوِيَّةٍ، "
            "وَفَعِّلِ التَّحَقُّقَ الثُّنَائِيَّ، وَلَا تَفْتَحْ رَوَابِطَ مَجْهُولَةً، "
            "وَحَدِّثْ أَجْهِزَتَكَ بِانْتِظَامٍ. "
        ) * 3
        payload = {
            "topic": "Protect Your Accounts",
            "script": script,
            "caption": "نَصَائِحُ لِحِمَايَةِ حِسَابَاتِكَ. #أَمَان",
            "scenes": [
                {"heading": f"Scene {i}", "body": "Use a strong security habit."}
                for i in range(1, 6)
            ],
        }
        truncated = Mock(name="truncated-response")
        truncated.gemini_model = "gemini-primary"
        truncated.json.return_value = {
            "candidates": [{
                "finishReason": "MAX_TOKENS",
                "content": {"parts": [{"text": '{"topic":"partial'}]},
            }]
        }
        complete = Mock(name="complete-response")
        complete.gemini_model = "gemini-lite"
        complete.json.return_value = {
            "candidates": [{
                "finishReason": "STOP",
                "content": {"parts": [{"text": __import__("json").dumps(payload, ensure_ascii=False)}]},
            }]
        }
        post.side_effect = [truncated, complete]

        with patch.object(generator, "gemini_model_candidates",
                          return_value=["gemini-primary", "gemini-lite"]):
            result = generator.generate_script("key", "cybersecurity", "account security")

        self.assertEqual(result["topic"], "Protect Your Accounts")
        self.assertEqual(post.call_count, 2)
        first_config = post.call_args_list[0].args[1]["generationConfig"]
        second_config = post.call_args_list[1].args[1]["generationConfig"]
        self.assertEqual(first_config["thinkingConfig"]["thinkingLevel"], "LOW")
        self.assertEqual(first_config["maxOutputTokens"], 8192)
        self.assertEqual(second_config["thinkingConfig"]["thinkingLevel"], "LOW")
        self.assertEqual(post.call_args_list[1].kwargs["excluded_models"], {"gemini-primary"})


if __name__ == "__main__":
    unittest.main()
