"""Provider endpoint tests, including Google's Gemini OpenAI-compatible root."""
import unittest

from master.pool import KeyPool


class GeminiEndpointTests(unittest.TestCase):
    def test_versioned_and_unversioned_base_urls(self):
        cases = {
            "https://api.openai.com": "https://api.openai.com/v1/chat/completions",
            "https://api.openai.com/v1": "https://api.openai.com/v1/chat/completions",
            "https://generativelanguage.googleapis.com/v1beta/openai": "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions",
            "https://generativelanguage.googleapis.com/v1beta/openai/": "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions",
            "https://gateway.example/api/v1beta/openai": "https://gateway.example/api/v1beta/openai/chat/completions",
        }
        for base, expected in cases.items():
            with self.subTest(base=base):
                self.assertEqual(KeyPool._endpoint(base, "/v1/chat/completions"), expected)
                models = expected.rsplit("/chat/completions", 1)[0] + "/models"
                self.assertEqual(KeyPool._endpoint(base, "/v1/models"), models)

    def test_normalise_removes_query_and_duplicate_slashes(self):
        self.assertEqual(
            KeyPool._normalise_base("https://example.test//api/v1//"),
            "https://example.test/api/v1",
        )
