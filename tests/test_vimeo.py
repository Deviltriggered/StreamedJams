import unittest
from unittest.mock import patch

from downloader import VimeoPage, vimeo_api


DOWNLOAD = "https://player.vimeo.com/progressive_redirect/download/123/rendition/720p/example.mp4"


class VimeoPermissions(unittest.TestCase):
    def test_page_accepts_only_official_download_links_for_the_same_clip(self):
        page = VimeoPage("https://vimeo.com/123", "123")
        page.feed(f"""
            <a href="{DOWNLOAD}">Download 720p</a>
            <a download href="{DOWNLOAD.replace('/download/', '/playback/')}">Playback</a>
            <a href="{DOWNLOAD.replace('/123/', '/321/')}">Another clip</a>
            <a href="{DOWNLOAD.replace('player.vimeo.com', 'other.example')}">Other provider</a>
        """)
        self.assertEqual(list(page.links), [DOWNLOAD])

    @patch("downloader.requests.get")
    def test_api_download_requires_public_video_and_viewer_permission(self, request):
        response = request.return_value
        response.status_code = 200
        body = {"name": "Example", "privacy": {"view": "anybody", "download": False},
                "download": [{"link": DOWNLOAD, "height": 720}]}
        response.json.return_value = body
        self.assertEqual(vimeo_api("123", "test-token"), (None, {}))
        body["privacy"] = {"view": "nobody", "download": True}
        self.assertEqual(vimeo_api("123", "test-token"), (None, {}))
        body["privacy"]["view"] = "anybody"
        self.assertEqual(vimeo_api("123", "test-token"), ("Example", {DOWNLOAD: body["download"][0]}))
