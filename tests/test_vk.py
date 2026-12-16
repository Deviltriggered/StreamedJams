import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import urlsplit
from zipfile import ZipFile

from downloader import album_source, download_playlist, normalize_vk_video, vk_playlist_id


class VkLinks(unittest.TestCase):
    def test_only_vk_playlist_roots_enable_batch_downloads(self):
        self.assertEqual(vk_playlist_id(urlsplit("https://vkvideo.ru/playlist/-12_3?from=feed")), "-12_3")
        self.assertEqual(vk_playlist_id(urlsplit("https://vk.com/video/playlist/-12_3/")), "-12_3")
        self.assertIsNone(vk_playlist_id(urlsplit("https://vkvideo.ru/playlist/-12_3/video-12_5")))
        self.assertIsNone(vk_playlist_id(urlsplit("https://example.test/playlist/-12_3")))

    def test_normalizes_vk_live_and_clip_permalinks(self):
        cases = {
            "https://vkvideo.ru/live-12_34?list=xyz": "https://vkvideo.ru/video-12_34?list=xyz",
            "https://m.vk.com/clips/clip123_456": "https://m.vk.com/video123_456",
            "https://vk.ru/club123?z=clip-12_34%2Ffeed&list=xyz": "https://vk.ru/video-12_34?list=xyz",
            "https://vk.com/club123#z=live-12_34": "https://vk.com/video-12_34",
            "https://other.example/live-12_34": "https://other.example/live-12_34",
            "https://vk.com/video-12_34": "https://vk.com/video-12_34",
        }
        for original, normalized in cases.items():
            with self.subTest(original=original):
                self.assertEqual(normalize_vk_video(original, urlsplit(original)), normalized)

    def test_only_album_links_enable_album_mode(self):
        self.assertEqual(album_source(urlsplit("https://vk.ru/photos-123?z=album-123_42%2Ffeed")),
                         ("VKontakte", "https://vk.ru/album-123_42"))
        self.assertIsNone(album_source(urlsplit("https://vk.ru/photos-123")))
        self.assertIsNone(album_source(urlsplit("https://other.example/album-123_42")))

    @patch("downloader.require_tools")
    @patch("downloader.inspect_link")
    @patch("downloader.download")
    def test_playlist_zip_preserves_order_and_selected_resolution(self, download, inspect, _):
        playlist = ["https://vkvideo.ru/video-9_2", "https://vkvideo.ru/video-9_1"]
        formats = {"video": [{"key": "large", "height": 720}, {"key": "small", "height": 360}]}
        inspect.side_effect = [{"title": "Second on the site", "formats": formats},
                               {"title": "First on the site", "formats": formats}]

        def result(info, mode, choice, directory, progress, *, limit):
            self.assertEqual((mode, choice), ("video", "small"))
            self.assertGreater(limit, 0)
            path = directory / "source.mp4"
            path.write_bytes(info["title"].encode())
            return path

        download.side_effect = result
        with TemporaryDirectory() as work:
            path = download_playlist(playlist, Path(work), lambda *_: None, max_height=360)
            with ZipFile(path) as album:
                self.assertEqual(album.namelist(), ["01 Second on the site.mp4", "02 First on the site.mp4"])
                self.assertIsNone(album.testzip())
        self.assertEqual([item.args[0] for item in inspect.call_args_list], playlist)
