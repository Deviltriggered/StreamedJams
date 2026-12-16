import json
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

from downloader import inspect_link
from social_sources import instagram_post, tiktok_post


class SocialDownloads(unittest.TestCase):
    @patch("social_sources.Post.from_shortcode")
    @patch("social_sources.get_json_structure")
    def test_instagram_carousel_filters_restricted_video(self, metadata, load):
        load.return_value.caption = "Public carousel"
        metadata.return_value = {"node": {"carousel_media": [
            {"media_type": 1, "display_url": "https://scontent.cdninstagram.com/photo.jpg"},
            {"media_type": 2, "video_url": "https://scontent.cdninstagram.com/private.mp4"},
            {"media_type": 2, "can_download": True, "video_url": "https://scontent.cdninstagram.com/allowed.mp4"},
        ]}}
        title, assets = instagram_post(urlsplit("https://www.instagram.com/p/Photo2/"))
        self.assertEqual(title, "Public carousel")
        self.assertEqual([asset["url"].rsplit("/", 1)[-1] for asset in assets], ["photo.jpg", "allowed.mp4"])

    def test_tiktok_does_not_substitute_playback_when_download_is_unavailable(self):
        url = "https://www.tiktok.com/@author/video/1234"
        item = {"desc": "Example", "id": "1234", "video": {"playAddr": "https://v.tiktokcdn.com/video.mp4"}}

        def page():
            payload = {"__DEFAULT_SCOPE__": {"webapp.video-detail": {"itemInfo": {"itemStruct": item}}}}
            return f'<script id="__UNIVERSAL_DATA_FOR_REHYDRATION__">{json.dumps(payload)}</script>'.encode()

        self.assertEqual(tiktok_post(url, page()), ("Example", []))
        item["video"]["downloadAddr"] = "https://v.tiktokcdn.com/download.mp4"
        item["itemControl"] = {"canDownload": False}
        self.assertEqual(tiktok_post(url, page()), ("Example", []))
        item["itemControl"]["canDownload"] = True
        with patch("downloader.public_document", return_value=(url, page())):
            result = inspect_link(url)
        self.assertEqual(result["_social_files"]["1"]["url"], item["video"]["downloadAddr"])
        self.assertEqual(set(result["formats"]), {"video", "silent", "audio"})
