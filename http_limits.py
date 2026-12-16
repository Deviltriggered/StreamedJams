"""Coordinate cooldowns for sources that return HTTP 429."""

import math
import re
import threading
import time
from datetime import timezone
from email.utils import parsedate_to_datetime

from converter import MediaError

ACCESS_ERRORS = frozenset({401, 403, 407, 429, 451})


def check_download_access(response):
    status = response.status_code
    if status not in ACCESS_ERRORS:
        return
    if status == 429:
        wait = retry_after(response.headers.get("Retry-After"), time.time())
        suffix = f" Try again in {wait} seconds." if wait is not None else " Try again later."
        raise MediaError(f"The source rate limited this request (HTTP 429).{suffix}")
    raise MediaError(f"The source restricted downloads (HTTP {status}).")


def retry_after(value, now):
    value = (value or "").strip()
    if re.fullmatch(r"[0-9]{1,12}", value):
        return int(value)
    if value.isascii() and value.isdigit():
        return 10 ** 12
    try:
        date = parsedate_to_datetime(value)
        if date.tzinfo is None:
            date = date.replace(tzinfo=timezone.utc)
        return max(0, math.ceil(date.timestamp() - now))
    except (TypeError, ValueError, OverflowError, OSError):
        return None


class DownloadThrottle:
    def __init__(self, provider, *, max_wait=60, spacing=0.6, wait=time.sleep, monotonic=time.monotonic, wall_time=time.time):
        self.provider = provider
        self.max_wait = max_wait
        self.spacing = spacing
        self.wait = wait
        self.monotonic = monotonic
        self.wall_time = wall_time
        self.lock = threading.Lock()
        self.not_before = 0.0
        self.rate_limited_until = 0.0

    def request(self, send, notify):
        deadline = self.monotonic() + self.max_wait
        for attempt in range(3):
            while True:
                # Reserve the next slot so parallel downloads cannot ignore a cooldown or send a burst.
                with self.lock:
                    now = self.monotonic()
                    delay = self.not_before - now
                    limited = now < self.rate_limited_until
                    if delay <= 0:
                        self.not_before = now + self.spacing
                        break
                if now + delay > deadline:
                    if limited:
                        raise self.limited(delay)
                    raise MediaError(f"{self.provider} is busy. Try again shortly.")
                if limited and delay >= 1:
                    notify(f"{self.provider} rate limit (HTTP 429). Retrying in {math.ceil(delay)} seconds.")
                self.wait(delay)

            response = send()
            if response.status_code != 429:
                return response
            proposed = retry_after(response.headers.get("Retry-After"), self.wall_time())
            response.close()
            delay = max(1, proposed) if proposed is not None else (10 << attempt)
            with self.lock:
                self.not_before = max(self.not_before, self.monotonic() + delay)
                self.rate_limited_until = self.not_before
                remaining = self.not_before - self.monotonic()
            if attempt == 2 or self.monotonic() + remaining > deadline:
                raise self.limited(remaining)

    def limited(self, remaining):
        return MediaError(f"{self.provider} rate limit (HTTP 429). Retry in {math.ceil(remaining)} seconds.")
