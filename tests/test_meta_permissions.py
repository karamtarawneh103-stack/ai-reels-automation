import unittest

from control_api.provider_verification import missing_meta_permissions


class MetaPermissionTests(unittest.TestCase):
    def test_facebook_requires_read_and_publish_permissions(self):
        permissions = [{"permission": "pages_show_list", "status": "granted"}]
        self.assertEqual(
            missing_meta_permissions(permissions, "facebook"),
            ["pages_manage_engagement", "pages_manage_posts", "pages_read_engagement"],
        )

    def test_instagram_requires_basic_and_publish_permissions(self):
        permissions = [
            {"permission": "instagram_basic", "status": "granted"},
            {"permission": "instagram_content_publish", "status": "declined"},
        ]
        self.assertEqual(
            missing_meta_permissions(permissions, "instagram"),
            ["instagram_content_publish"],
        )

    def test_all_required_permissions_must_be_explicitly_granted(self):
        permissions = [
            {"permission": "pages_show_list", "status": "granted"},
            {"permission": "pages_read_engagement", "status": "granted"},
            {"permission": "pages_manage_posts", "status": "granted"},
            {"permission": "pages_manage_engagement", "status": "granted"},
        ]
        self.assertEqual(missing_meta_permissions(permissions, "facebook"), [])
        permissions = [
            {"permission": "instagram_basic", "status": "granted"},
            {"permission": "instagram_content_publish", "status": "granted"},
        ]
        self.assertEqual(missing_meta_permissions(permissions, "instagram"), [])

    def test_unknown_meta_platform_is_rejected(self):
        with self.assertRaises(ValueError):
            missing_meta_permissions([], "threads")


if __name__ == "__main__":
    unittest.main()
