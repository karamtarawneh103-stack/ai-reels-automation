from __future__ import annotations

import unittest

import httpx

from workers.publishers.common import GraphApiError, PublisherError
from workers.publishers.live_graph_client import GRAPH_API_VERSION, LiveGraphApiClient


TOKEN = "private-meta-token-for-test-only"


class LiveGraphApiClientTests(unittest.TestCase):
    def client(self, handler):
        return LiveGraphApiClient(TOKEN, transport=httpx.MockTransport(handler))

    def test_post_uses_bearer_header_only_and_never_retries(self):
        requests = []

        def handler(request):
            requests.append(request)
            return httpx.Response(200, json={"id": "post-1"}, request=request)

        client = self.client(handler)
        result = client.request("POST", "/1626432154290530/feed", {"message": "hello"})

        self.assertEqual(result, {"id": "post-1"})
        self.assertEqual(len(requests), 1)
        request = requests[0]
        self.assertEqual(request.url.host, "graph.facebook.com")
        self.assertEqual(request.url.path, f"/{GRAPH_API_VERSION}/1626432154290530/feed")
        self.assertEqual(request.headers.get("Authorization"), f"Bearer {TOKEN}")
        self.assertNotIn(TOKEN, str(request.url))
        self.assertNotIn(TOKEN, request.content.decode("utf-8"))
        self.assertNotIn(TOKEN, repr(client))
        self.assertNotIn(TOKEN, str(client))

    def test_post_rate_limit_is_non_retryable_and_uncertain_without_retry(self):
        requests = []

        def handler(request):
            requests.append(request)
            return httpx.Response(429, json={"error": {"message": "rate limited"}}, request=request)

        client = self.client(handler)
        with self.assertRaises(GraphApiError) as caught:
            client.request("POST", "/page/feed", {"message": "post"})
        self.assertFalse(caught.exception.retryable)
        self.assertTrue(caught.exception.uncertain)
        self.assertEqual(caught.exception.error_code, "meta_rate_limited")
        self.assertEqual(len(requests), 1)

    def test_post_server_error_is_uncertain_and_get_server_error_is_retryable(self):
        post_calls = []
        post_client = self.client(
            lambda request: (
                post_calls.append(request)
                or httpx.Response(503, json={"error": "unavailable"}, request=request)
            )
        )
        with self.assertRaises(GraphApiError) as post_error:
            post_client.request("POST", "/page/feed", {"message": "post"})
        self.assertTrue(post_error.exception.uncertain)
        self.assertFalse(post_error.exception.retryable)
        self.assertEqual(len(post_calls), 1)

        get_calls = []
        get_client = self.client(
            lambda request: (
                get_calls.append(request)
                or httpx.Response(503, json={"error": "unavailable"}, request=request)
            )
        )
        with self.assertRaises(GraphApiError) as get_error:
            get_client.request("GET", "/post-1", {"fields": "id"})
        self.assertFalse(get_error.exception.uncertain)
        self.assertTrue(get_error.exception.retryable)
        self.assertEqual(len(get_calls), 1)

    def test_post_transport_failure_is_uncertain_without_retry(self):
        calls = []

        def handler(request):
            calls.append(request)
            raise httpx.ConnectError("provider response was lost", request=request)

        client = self.client(handler)
        with self.assertRaises(PublisherError) as caught:
            client.request("POST", "/page/feed", {"message": "post"})
        self.assertTrue(caught.exception.uncertain)
        self.assertFalse(caught.exception.retryable)
        self.assertEqual(caught.exception.error_code, "meta_publish_result_unknown")
        self.assertEqual(len(calls), 1)

    def test_redirects_are_not_followed(self):
        calls = []

        def handler(request):
            calls.append(request)
            return httpx.Response(
                302,
                headers={"Location": "https://attacker.example/collect"},
                request=request,
            )

        client = self.client(handler)
        with self.assertRaisesRegex(PublisherError, "meta_redirect_blocked"):
            client.request("GET", "/page", {"fields": "id"})
        self.assertEqual(len(calls), 1)

    def test_rejects_secret_parameters_invalid_methods_and_absolute_paths(self):
        client = self.client(lambda request: httpx.Response(200, json={}, request=request))
        with self.assertRaisesRegex(PublisherError, "meta_graph_credential_parameter_blocked"):
            client.request("GET", "/page", {"access_token": TOKEN})
        with self.assertRaisesRegex(PublisherError, "meta_http_method_blocked"):
            client.request("DELETE", "/page", {})
        with self.assertRaisesRegex(PublisherError, "meta_graph_path_invalid"):
            client.request("GET", "https://attacker.example/page", {})

    def test_upload_file_uses_bearer_header_and_multipart_body(self):
        requests = []

        def handler(request):
            requests.append(request)
            return httpx.Response(200, json={"id": "photo-1"}, request=request)

        client = self.client(handler)
        result = client.upload_file(
            "/1626432154290530/photos",
            {"published": "true", "message": "Approved"},
            file_field="source",
            filename="photo.jpg",
            content=b"image-bytes",
            mime_type="image/jpeg",
        )
        self.assertEqual(result["id"], "photo-1")
        self.assertEqual(len(requests), 1)
        request = requests[0]
        self.assertEqual(request.headers.get("Authorization"), f"Bearer {TOKEN}")
        self.assertIn("multipart/form-data", request.headers.get("Content-Type", ""))
        self.assertIn(b"image-bytes", request.content)
        self.assertNotIn(TOKEN, str(request.url))
        self.assertNotIn(TOKEN, request.content.decode("latin-1"))

    def test_post_2xx_invalid_json_or_unexpected_shape_is_uncertain(self):
        responses = [
            httpx.Response(200, content=b"not-json", headers={"Content-Type": "application/json"}),
            httpx.Response(200, json=["unexpected"]),
        ]
        for response in responses:
            calls = []
            def handler(request, response=response):
                calls.append(request)
                return response
            client = self.client(handler)
            with self.assertRaises(PublisherError) as caught:
                client.request("POST", "/page/feed", {"message": "post"})
            self.assertTrue(caught.exception.uncertain)
            self.assertFalse(caught.exception.retryable)
            self.assertEqual(caught.exception.error_code, "meta_publish_result_unknown")
            self.assertEqual(len(calls), 1)

    def test_upload_file_validates_path_and_params_before_network(self):
        calls = []
        client = self.client(lambda request: (calls.append(request) or httpx.Response(200, json={"id": "x"}, request=request)))
        valid = {
            "file_field": "source", "filename": "photo.jpg",
            "content": b"image-bytes", "mime_type": "image/jpeg",
        }
        cases = [
            ("https://attacker.example/upload", {}, "meta_graph_path_invalid"),
            ("/page/photos?access_token=leak", {}, "meta_graph_path_invalid"),
            ("/page/photos", {"access_token": TOKEN}, "meta_graph_credential_parameter_blocked"),
            ("/page/photos", None, "meta_graph_params_invalid"),
        ]
        for path, params, expected in cases:
            with self.subTest(expected=expected):
                with self.assertRaisesRegex(PublisherError, expected):
                    client.upload_file(path, params, **valid)
        self.assertEqual(calls, [])

    def test_upload_file_2xx_invalid_json_is_uncertain(self):
        calls = []
        client = self.client(lambda request: (
            calls.append(request)
            or httpx.Response(200, content=b"not-json", headers={"Content-Type": "application/json"}, request=request)
        ))
        with self.assertRaises(PublisherError) as caught:
            client.upload_file(
                "/page/photos", {"published": "true"}, file_field="source",
                filename="photo.jpg", content=b"image-bytes", mime_type="image/jpeg",
            )
        self.assertTrue(caught.exception.uncertain)
        self.assertFalse(caught.exception.retryable)
        self.assertEqual(caught.exception.error_code, "meta_publish_result_unknown")
        self.assertEqual(len(calls), 1)

    def test_upload_file_rejects_unsupported_mime_and_invalid_field(self):
        client = self.client(lambda request: httpx.Response(200, json={}, request=request))
        with self.assertRaisesRegex(PublisherError, "facebook_media_mime_unsupported"):
            client.upload_file(
                "/page/photos", {}, file_field="source", filename="bad.bin",
                content=b"bytes", mime_type="application/octet-stream",
            )
        with self.assertRaisesRegex(PublisherError, "facebook_media_upload_descriptor_invalid"):
            client.upload_file(
                "/page/photos", {}, file_field="file", filename="photo.jpg",
                content=b"bytes", mime_type="image/jpeg",
            )


if __name__ == "__main__":
    unittest.main()
