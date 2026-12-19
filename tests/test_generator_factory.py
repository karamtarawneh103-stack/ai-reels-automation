import tempfile
import unittest

from control_api.studio_repository import InMemoryStudioRepository
from workers.generators.factory import build_generation_handlers


class NoCallSession:
    def __init__(self):
        self.calls = []

    def get(self, *args, **kwargs):
        self.calls.append(("get", args, kwargs))
        raise AssertionError("Factory construction must not make HTTP requests")

    def post(self, *args, **kwargs):
        self.calls.append(("post", args, kwargs))
        raise AssertionError("Factory construction must not make HTTP requests")


class GeneratorFactoryTests(unittest.TestCase):
    def test_factory_exposes_only_generation_handlers_without_network_calls(self):
        repository = InMemoryStudioRepository()
        gemini_session = NoCallSession()
        saraya_session = NoCallSession()
        wikimedia_session = NoCallSession()
        with tempfile.TemporaryDirectory() as directory:
            handlers = build_generation_handlers(
                repository,
                "00000000-0000-4000-8000-000000000001",
                gemini_api_key="test-only",
                gemini_model="gemini-3.8-flash",
                gemini_session=gemini_session,
                saraya_session=saraya_session,
                wikimedia_session=wikimedia_session,
                voice_generator=object(),
                renderer=object(),
                workdir_root=directory,
            )
        self.assertEqual(
            set(handlers),
            {"facebook_news_generate", "instagram_reels_generate"},
        )
        self.assertTrue(all(callable(handler) for handler in handlers.values()))
        self.assertEqual(gemini_session.calls, [])
        self.assertEqual(saraya_session.calls, [])
        self.assertEqual(wikimedia_session.calls, [])

    def test_factory_requires_owner_id(self):
        with self.assertRaises(ValueError):
            build_generation_handlers(InMemoryStudioRepository(), "not-a-uuid")


if __name__ == "__main__":
    unittest.main()
