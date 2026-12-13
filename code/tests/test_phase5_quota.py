"""A long server Retry-After must not turn quota exhaustion into a hung pilot."""
import sys
from pathlib import Path
import unittest
import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from providers.gemini import GeminiMediaAdapter, ProviderQuotaError


class QuotaTests(unittest.TestCase):
    def test_daily_quota_is_latched_before_sdk_backoff(self):
        adapter = GeminiMediaAdapter()
        response = httpx.Response(429, headers={"retry-after": "81923"},
                                  json={"error": {"message": "20 requests per day"}})
        with self.assertRaises(ProviderQuotaError):
            adapter._check_quota_response(response)
        # No credentials or client are required once the run has been stopped.
        with self.assertRaises(ProviderQuotaError):
            adapter.call_observe(system_prompt="", parts=(), json_schema={})
        self.assertIsNone(adapter._client)

    def test_success_and_short_throttle_do_not_latch(self):
        adapter = GeminiMediaAdapter()
        adapter._check_quota_response(httpx.Response(200, json={}))
        adapter._check_quota_response(httpx.Response(429, headers={"retry-after": "1"}, json={}))
        self.assertIsNone(adapter._quota_error)
