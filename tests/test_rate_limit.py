import unittest
from datetime import datetime, timezone
from email.utils import format_datetime
from unittest.mock import Mock

from converter import MediaError
from http_limits import DownloadThrottle, retry_after


class RateLimits(unittest.TestCase):
    def setUp(self):
        self.now = 0.0
        self.delays = []
        self.messages = []
        self.policy = DownloadThrottle("Flickr", max_wait=60, wait=self.advance, monotonic=lambda: self.now,
                                     wall_time=lambda: 1_767_225_600 + self.now)

    def advance(self, delay):
        self.delays.append(delay)
        self.now += delay

    def response(self, status, header=None):
        return Mock(status_code=status, headers={"Retry-After": header} if header else {})

    def test_numeric_and_http_date(self):
        blocked = self.response(429, "3")
        dated = self.response(429, format_datetime(datetime.fromtimestamp(1_767_225_610, timezone.utc), usegmt=True))
        accepted = self.response(200)
        request = Mock(side_effect=[blocked, dated, accepted])
        self.assertIs(self.policy.request(request, self.messages.append), accepted)
        self.assertEqual(self.delays, [3, 7])
        self.assertEqual(request.call_count, 3)
        blocked.close.assert_called_once()
        dated.close.assert_called_once()
        self.assertIsNone(retry_after("n/a", 0))

    def test_long_retry_after_applies_to_the_next_job(self):
        request = Mock(return_value=self.response(429, "120"))
        with self.assertRaisesRegex(MediaError, "in 120"):
            self.policy.request(request, self.messages.append)
        with self.assertRaisesRegex(MediaError, "in 120"):
            self.policy.request(request, self.messages.append)
        self.assertEqual(request.call_count, 1)
        self.assertFalse(self.delays)

    def test_missing_header_uses_bounded_backoff(self):
        request = Mock(side_effect=[self.response(429), self.response(429), self.response(429)])
        with self.assertRaisesRegex(MediaError, "HTTP 429"):
            self.policy.request(request, self.messages.append)
        self.assertEqual(request.call_count, 3)
        self.assertEqual(self.delays, [10, 20])
