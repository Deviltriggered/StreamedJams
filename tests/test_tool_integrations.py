import io
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import urlsplit
from zipfile import ZipFile

import requests
from spotipy.exceptions import SpotifyException
from PIL import Image

from aria2_transfer import try_aria2
from converter import MediaError
from downloader import download, inspect_commons
from http_limits import DownloadThrottle
from spotify_source import inspect_spotify, search_spotify


class CommonsTest(unittest.TestCase):
    @patch("downloader.public_url")
    @patch("requests.Session.request")
    def test_api_and_original_file_share_429_cooldown(self, request, _validate):
        now = [0]
        request_times = []
        asset = "https://upload.wikimedia.org/wikipedia/commons/1/11/Example.png"
        params = {"query": {"pages": [{"pageid": 1, "title": "File:Example.png", "imageinfo": [
            {"url": asset, "extmetadata": {"LicenseShortName": {"value": "Public domain"}}},
        ]}]}}
        photo = io.BytesIO()
        Image.new("RGB", (40, 30), "red").save(photo, format="PNG")
        sequence = iter(((429, b"", {"Retry-After": "7"}), (200, json.dumps(params).encode(), {}),
                         (429, b"", {"Retry-After": "9"}), (200, photo.getvalue(), {})))

        def respond(_method, url, **_kwargs):
            request_times.append(now[0])
            status, body, headers = next(sequence)
            response = requests.Response()
            response.url = url
            response.status_code = status
            response.headers.update(headers)
            response.raw = io.BytesIO(body)
            return response

        def wait(seconds):
            now[0] += seconds

        request.side_effect = respond
        throttle = DownloadThrottle("Wikimedia Commons", wait=wait, monotonic=lambda: now[0], spacing=6)
        notes = []
        with patch("downloader.commons_throttle", throttle), TemporaryDirectory() as work:
            result = inspect_commons(urlsplit("https://commons.wikimedia.org/wiki/Category:Example"),
                                     lambda _, note: notes.append(note))
            archive = download(result, "album", "0", Path(work), lambda _, note: notes.append(note))
            with ZipFile(archive) as output:
                self.assertEqual(set(output.namelist()), {"0001.png", "credits.json"})
        self.assertEqual(request_times, [0, 7, 13, 22])
        retry_notes = [note for note in notes if "HTTP 429" in note]
        self.assertEqual(len(retry_notes), 2)

    @patch("downloader.fetch_direct")
    @patch("downloader.commons_pages")
    def test_credit_manifest_matches_files_and_ignores_unknown_licenses(self, pages, fetch):
        asset = "https://upload.wikimedia.org/wikipedia/commons/1/11/Example.png"
        detail = {"url": asset, "extmetadata": {
            "LicenseShortName": {"value": "CC BY-SA 4.0"}, "Artist": {"value": "<b>A. Example</b>"},
        }}
        restricted = {**detail, "extmetadata": {"LicenseShortName": {"value": "CC BY-NC 4.0"}}}
        pages.return_value = [{"title": "File:Example.png", "imageinfo": [item]} for item in (
            detail, {**detail, "extmetadata": {}}, restricted, {**detail, "url": "https://other.example/image.png"},
        )]
        result = inspect_commons(urlsplit("https://commons.wikimedia.org/wiki/Category:Example"))
        self.assertEqual(result["photo_count"], 1)

        def image_file(_url, dest, *_args, **_kwargs):
            Image.new("RGB", (40, 30), "red").save(dest, format="PNG")

        fetch.side_effect = image_file
        with TemporaryDirectory() as work:
            path = download(result, "album", "0", Path(work), lambda *_: None)
            with ZipFile(path) as archive:
                self.assertEqual(archive.namelist(), ["0001.png", "credits.json"])
                credits = json.loads(archive.read("credits.json"))
                self.assertEqual((credits[0]["file"], credits[0]["creator"]), ("0001.png", "A. Example"))
                self.assertEqual(credits[0]["license"], "CC BY-SA 4.0")
        self.assertNotIn("file", result["_credits"][0])


class SpotifyTest(unittest.TestCase):
    @patch("spotify_source.spotify_client")
    def test_title_search_uses_authorized_catalog_client(self, factory):
        factory.return_value.search.return_value = {"tracks": {"items": [
            {"id": "4cOdK2wGLETKBW3PvgPWqT", "name": "Example", "artists": [{"name": "Artist"}]},
        ]}}
        result = search_spotify("Example title")
        factory.return_value.search.assert_called_once_with(q="Example title", type="track", limit=8)
        self.assertEqual(result["results"], [{"title": "Example", "artist": "Artist",
                                               "url": "https://open.spotify.com/track/4cOdK2wGLETKBW3PvgPWqT"}])

    @patch("spotify_source.spotify_client")
    def test_premium_requirement_is_reported_without_raw_api_error(self, factory):
        factory.return_value.search.side_effect = SpotifyException(403, -1, "Active premium subscription required")
        result = search_spotify("Example title")
        self.assertIn("active Premium subscription", result["search_note"])
        self.assertEqual(result["results"], [])

    @patch("spotify_source.requests.get")
    @patch("spotify_source.web_api_track", return_value=None)
    def test_oembed_returns_the_original_link_without_download_formats(self, _api, get):
        response = get.return_value.__enter__.return_value
        response.status_code = 200
        response.json.return_value = {"title": "Example & title", "thumbnail_url": "https://i.scdn.co/image/example"}
        result = inspect_spotify(urlsplit("https://open.spotify.com/intl-es/track/4cOdK2wGLETKBW3PvgPWqT?si=share"))
        self.assertEqual(result["formats"], {})
        self.assertEqual(result["guide"]["url"], "https://open.spotify.com/track/4cOdK2wGLETKBW3PvgPWqT")
        self.assertEqual(result["title"], "Example & title")
        self.assertEqual(get.call_args.kwargs["params"]["url"], "https://open.spotify.com/track/4cOdK2wGLETKBW3PvgPWqT")


class AriaTransferTest(unittest.TestCase):
    @patch.dict("os.environ", {"STREAMEDJAMS_ARIA2": "1"})
    @patch("aria2_transfer.shutil.which", return_value="aria2c")
    @patch("downloader.open_url")
    def test_access_denial_does_not_enable_a_fallback_download(self, open_url, _which):
        response = requests.Response()
        response.status_code = 429
        response._content = b""
        response._content_consumed = True
        open_url.return_value = response
        with self.assertRaisesRegex(MediaError, "429"):
            try_aria2("https://example.org/media", Path("ignored"), 2**31, lambda *_: None, open_url)
