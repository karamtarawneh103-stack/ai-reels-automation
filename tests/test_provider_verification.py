import asyncio
import unittest

import httpx

from control_api.provider_verification import (
    verify_instagram_unified_assets,
    verify_meta_assets,
    verify_youtube_identity,
)


class ProviderVerificationTests(unittest.TestCase):
    def test_youtube_returns_only_authenticated_channel_identity(self):
        seen = {}

        def handler(request):
            seen["url"] = str(request.url)
            seen["authorization"] = request.headers.get("Authorization")
            return httpx.Response(200, json={"items": [{
                "id": "UC123",
                "snippet": {"title": "HT Studio"},
            }]})

        async def run():
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
                return await verify_youtube_identity("secret-token", client=client)

        result = asyncio.run(run())
        self.assertEqual(result["status"], "connected")
        self.assertEqual(result["accounts"], [{
            "external_account_id": "UC123",
            "account_name": "HT Studio",
        }])
        self.assertIn("mine=true", seen["url"])
        self.assertEqual(seen["authorization"], "Bearer secret-token")
        self.assertNotIn("secret-token", str(result))

    def test_youtube_invalid_token_requires_reauthorization(self):
        async def run():
            async with httpx.AsyncClient(
                transport=httpx.MockTransport(
                    lambda request: httpx.Response(401, json={"error": {"message": "bad"}})
                )
            ) as client:
                return await verify_youtube_identity("token", client=client)

        result = asyncio.run(run())
        self.assertEqual(result["status"], "reauthorization_required")
        self.assertEqual(result["error_code"], "invalid_or_expired_token")

    def test_youtube_insufficient_scope_is_reported(self):
        async def run():
            async with httpx.AsyncClient(
                transport=httpx.MockTransport(
                    lambda request: httpx.Response(403, json={"error": {"message": "scope"}})
                )
            ) as client:
                return await verify_youtube_identity("token", client=client)

        self.assertEqual(asyncio.run(run())["status"], "permission_missing")

    def test_meta_returns_page_and_linked_instagram_identity_and_permissions(self):
        def handler(request):
            if request.url.path.endswith("/me/accounts"):
                return httpx.Response(200, json={"data": [{
                    "id": "page-1",
                    "name": "HT Studio Page",
                    "tasks": ["CREATE_CONTENT", "MODERATE"],
                    "instagram_business_account": {
                        "id": "ig-1",
                        "username": "htstudio",
                    },
                    "access_token": "must-not-be-returned",
                }]})
            return httpx.Response(200, json={"data": [
                {"permission": "pages_show_list", "status": "granted"},
                {"permission": "instagram_basic", "status": "granted"},
            ]})

        async def run():
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
                return await verify_meta_assets("secret-token", "v27.0", client=client)

        result = asyncio.run(run())
        self.assertEqual(result["status"], "connected")
        self.assertEqual(result["facebook_pages"][0]["external_account_id"], "page-1")
        self.assertEqual(result["instagram_accounts"][0]["external_account_id"], "ig-1")
        self.assertEqual(result["permissions"][0]["permission"], "pages_show_list")
        self.assertNotIn("must-not-be-returned", str(result))
        self.assertNotIn("secret-token", str(result))

    def test_instagram_unified_login_reads_assigned_instagram_accounts(self):
        seen = []

        def handler(request):
            seen.append(request.url.path)
            if request.url.path.endswith("/me/assigned_instagram_accounts"):
                return httpx.Response(200, json={"data": [
                    {"id": "ig-789", "username": "htstudio"}
                ]})
            return httpx.Response(200, json={"data": [
                {"permission": "instagram_basic", "status": "granted"}
            ]})

        async def run():
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
                return await verify_instagram_unified_assets("secret-token", "v27.0", client=client)

        result = asyncio.run(run())
        self.assertEqual(result["status"], "connected")
        self.assertEqual(result["instagram_accounts"], [{
            "external_account_id": "ig-789",
            "account_name": "htstudio",
        }])
        self.assertIn("/v27.0/me/assigned_instagram_accounts", seen)
        self.assertNotIn("secret-token", str(result))

    def test_meta_expired_token_requires_reauthorization(self):
        def handler(request):
            return httpx.Response(400, json={"error": {"code": 190}})

        async def run():
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
                return await verify_meta_assets("token", "v27.0", client=client)

        self.assertEqual(asyncio.run(run())["status"], "reauthorization_required")

    def test_meta_rejects_invalid_graph_version(self):
        with self.assertRaises(ValueError):
            asyncio.run(verify_meta_assets("token", "latest"))


if __name__ == "__main__":
    unittest.main()
