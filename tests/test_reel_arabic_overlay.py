from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import ImageDraw

from workers.generators.instagram_reels_generator import (
    DEFAULT_ARABIC_TTS_VOICE,
    EdgeTTSVoiceGenerator,
    FFmpegReelRenderer,
    shape_arabic_overlay_text,
)


class ReelArabicOverlayAndVoiceTests(unittest.TestCase):
    def test_shape_arabic_overlay_text_reshapes_and_reorders_rtl(self):
        raw = "الطقس في الأردن اليوم"
        shaped = shape_arabic_overlay_text(raw)
        self.assertTrue(shaped)
        self.assertNotEqual(shaped, raw)
        has_presentation_form = any(
            0xFB50 <= ord(ch) <= 0xFDFF or 0xFE70 <= ord(ch) <= 0xFEFF
            for ch in shaped
        )
        self.assertTrue(has_presentation_form)
        # Bidi visual ordering places the first logical word ("الطقس") at the right end.
        words_visual = shaped.split()
        self.assertEqual(len(words_visual), 4)
        self.assertEqual(words_visual[-1], shape_arabic_overlay_text("الطقس"))
        self.assertEqual(words_visual[0], shape_arabic_overlay_text("اليوم"))
        self.assertEqual(shape_arabic_overlay_text(""), "")
        self.assertEqual(shape_arabic_overlay_text("   "), "")

    def test_overlay_draws_reshaped_text_right_aligned_inside_card(self):
        renderer = FFmpegReelRenderer()
        self.assertTrue(renderer._font_path and Path(renderer._font_path).is_file())

        recorded: list[dict[str, object]] = []
        original_draw_factory = ImageDraw.Draw

        def tracking_draw_factory(image):
            draw = original_draw_factory(image)
            original_text = draw.text

            def tracked_text(xy, text, *args, **kwargs):
                font = kwargs.get("font")
                bbox = draw.textbbox((0, 0), text, font=font)
                width = bbox[2] - bbox[0]
                recorded.append({
                    "x": xy[0],
                    "y": xy[1],
                    "width": width,
                    "text": text,
                })
                return original_text(xy, text, *args, **kwargs)

            draw.text = tracked_text
            return draw

        scene = {
            "heading": "حالة الطقس في الأردن",
            "body": "كتلة هوائية باردة تؤثر على المملكة مع أمطار متفرقة ورياح نشطة خلال الساعات القادمة.",
        }
        card_left, _card_top, card_right, _card_bottom = FFmpegReelRenderer.CARD_BOUNDS
        inner_left = card_left + FFmpegReelRenderer.CARD_PADDING_X
        inner_right = card_right - FFmpegReelRenderer.CARD_PADDING_X

        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "overlay.png"
            with patch("PIL.ImageDraw.Draw", side_effect=tracking_draw_factory):
                renderer._overlay(scene, output)
            self.assertTrue(output.is_file())
            self.assertGreater(output.stat().st_size, 0)

        self.assertGreaterEqual(len(recorded), 2)
        heading_call = recorded[0]
        self.assertEqual(heading_call["y"], 1350)
        self.assertEqual(heading_call["text"], shape_arabic_overlay_text(scene["heading"]))
        for call in recorded:
            x = int(call["x"])
            width = int(call["width"])
            self.assertGreaterEqual(x, inner_left)
            self.assertLessEqual(x + width, inner_right + 1)
            # Right-aligned lines end at inner_right unless clamped at inner_left.
            if x > inner_left:
                self.assertAlmostEqual(x + width, inner_right, delta=1)

    def test_default_arabic_tts_voice_is_jordanian_taim(self):
        self.assertEqual(DEFAULT_ARABIC_TTS_VOICE, "ar-JO-TaimNeural")
        with patch.dict(os.environ, {}, clear=True):
            generator = EdgeTTSVoiceGenerator()
            self.assertEqual(generator._voice, "ar-JO-TaimNeural")
        with patch.dict(os.environ, {"ARABIC_TTS_VOICE": "ar-JO-SanaNeural"}, clear=True):
            generator = EdgeTTSVoiceGenerator()
            self.assertEqual(generator._voice, "ar-JO-SanaNeural")
        explicit = EdgeTTSVoiceGenerator(voice="ar-SA-HamedNeural")
        self.assertEqual(explicit._voice, "ar-SA-HamedNeural")


if __name__ == "__main__":
    unittest.main()
