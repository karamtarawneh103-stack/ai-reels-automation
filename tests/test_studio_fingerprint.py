from __future__ import annotations

import re
import unittest
from datetime import datetime, timezone

from control_api.studio_fingerprint import canonical_payload_fingerprint


class StudioFingerprintTests(unittest.TestCase):
    def payload(self, targets=None, scheduled="2026-12-25T10:00:00+00:00"):
        return {
            "master_text": "\u0646\u0635 \u062d\u0642\u064a\u0642\u064a",
            "target_platforms": targets or ["facebook", "instagram"],
            "scheduled_for": scheduled,
            "media": {
                "media_type": "none",
                "asset_id": None,
                "mime_type": None,
                "size_mb": None,
                "duration_sec": None,
                "aspect_ratio": None,
                "has_public_url": False,
                "item_count": None,
            },
            "variants": {
                "facebook": {"message": "\u0631\u0633\u0627\u0644\u0629", "post_type": "text", "link_url": None, "first_comment": None},
                "instagram": {"caption": "\u0648\u0635\u0641", "post_type": "feed", "hashtags": [], "has_cover": False},
            },
        }

    def test_returns_server_side_sha256_hex(self):
        value = canonical_payload_fingerprint(self.payload())
        self.assertRegex(value, re.compile(r"^[0-9a-f]{64}$"))

    def test_target_platform_order_does_not_change_fingerprint(self):
        first = canonical_payload_fingerprint(self.payload(["facebook", "instagram"]))
        second = canonical_payload_fingerprint(self.payload(["instagram", "facebook"]))
        self.assertEqual(first, second)

    def test_schedule_change_changes_fingerprint(self):
        first = canonical_payload_fingerprint(self.payload())
        second = canonical_payload_fingerprint(self.payload(scheduled="2026-12-25T11:00:00+00:00"))
        self.assertNotEqual(first, second)

    def test_signed_supabase_preview_url_is_not_part_of_fingerprint(self):
        payload = self.payload()
        signed = "https://project.supabase.co/storage/v1/object/sign/studio-media/file?token=temporary"
        self.assertEqual(
            canonical_payload_fingerprint(payload, signed),
            canonical_payload_fingerprint(payload, None),
        )

    def test_public_https_asset_url_is_part_of_fingerprint(self):
        payload = self.payload()
        self.assertNotEqual(
            canonical_payload_fingerprint(payload, "https://cdn.example.com/a.jpg"),
            canonical_payload_fingerprint(payload, "https://cdn.example.com/b.jpg"),
        )

    def test_non_https_asset_url_is_rejected(self):
        with self.assertRaises(ValueError):
            canonical_payload_fingerprint(self.payload(), "http://example.com/a.jpg")


if __name__ == "__main__":
    unittest.main()
