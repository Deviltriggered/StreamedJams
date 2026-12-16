import unittest
from unittest.mock import patch
from urllib.parse import quote, urlsplit

from converter import MediaError
from downloader import inspect_link, normalize_youtube_video, unwrap_savefrom


class SaveFromLinks(unittest.TestCase):
    def test_extracts_the_source_and_preserves_its_parameters(self):
        source = "https://example.com/song.mp3?first=a%2Bb&second=%2F#start"
        for wrapper in (
            f"sfrom.net/{source}",
            f"https://savefrom.net/{source}",
            f"https://ru.savefrom.net/?url={quote(source, safe='')}&utm_source=test",
            f"https://en.savefrom.net/#url={quote(source, safe='')}",
        ):
            with self.subTest(wrapper=wrapper):
                self.assertEqual(unwrap_savefrom(wrapper), source)
        self.assertEqual(unwrap_savefrom("https://savefrom.net.example.com/song.mp3"),
                         "https://savefrom.net.example.com/song.mp3")

    def test_does_not_follow_the_wrapper_or_allow_a_private_source(self):
        for wrapper in ("https://savefrom.net/", "https://sfrom.net/ftp://example.com/song.mp3",
                        "sfrom.net/https://savefrom.net/https://example.com/song.mp3"):
            with self.subTest(wrapper=wrapper), self.assertRaises(MediaError):
                unwrap_savefrom(wrapper)
        with self.assertRaisesRegex(MediaError, "public servers"):
            inspect_link("sfrom.net/http://127.0.0.1/song.mp3")

    @patch("downloader.inspect_yandex_music")
    def test_wrapped_yandex_address_uses_the_same_platform_rules(self, inspect_music):
        source = "https://music.yandex.ru/album/17577186/track/89541844"
        with patch("downloader.socket.getaddrinfo", return_value=[
            (2, 1, 6, "", ("77.88.44.242", 0)),
        ]) as resolve:
            inspect_link(f"sfrom.net/{source}")
        self.assertEqual(inspect_music.call_args.args[0], source)
        self.assertEqual(resolve.call_args.args[0], "music.yandex.ru")


class SocialLinks(unittest.TestCase):
    @patch("downloader.PublicDownloader")
    @patch("downloader.instagram_post", return_value=None)
    @patch("downloader.public_document", side_effect=MediaError("Access restricted"))
    def test_publication_links_offer_the_platform_workflow_after_denial(self, fetch, instagram, extract):
        for platform, source in (
            ("Instagram", "https://www.instagram.com/reel/example/?igsh=share"),
            ("TikTok", "https://www.tiktok.com/@author/video/1234"),
            ("TikTok", "https://vm.tiktok.com/example/"),
        ):
            with self.subTest(source=source):
                result = inspect_link(f"https://savefrom.net/?url={quote(source, safe='')}")
                self.assertEqual(result["source"], platform)
                self.assertEqual(result["formats"], {})
                self.assertEqual(result["guide"]["url"], source)
        self.assertEqual(instagram.call_count, 1)
        self.assertEqual(fetch.call_count, 2)
        extract.assert_not_called()

    @patch("downloader.PublicDownloader")
    @patch("downloader.direct_info")
    def test_direct_media_on_platform_is_retained_and_html_does_not_fall_back(self, direct, extract):
        source = "https://www.tiktok.com/files/creator.mp4?token=example"
        direct.return_value = {"formats": {"video": []}}
        self.assertIs(inspect_link(source), direct.return_value)
        direct.assert_called_once_with(source)

        direct.return_value = None
        self.assertIn("guide", inspect_link(source))
        extract.assert_not_called()

    def test_publication_guidance_rejects_embedded_credentials(self):
        with self.assertRaises(MediaError):
            inspect_link("https://user:pass@www.instagram.com/reel/example/")


class YouTubeLinks(unittest.TestCase):
    video_id = "aqz-KE-bpKQ"
    canonical = f"https://www.youtube.com/watch?v={video_id}"

    def test_single_video_links_are_normalized(self):
        for source in (
            self.canonical,
            f"https://youtu.be/{self.video_id}?si=share&t=20",
            f"https://m.youtube.com/watch?list=PL123&v={self.video_id}&index=2#t=20",
            f"https://music.youtube.com/watch?v={self.video_id}",
            f"https://www.youtube.com/shorts/{self.video_id}/?feature=share",
            f"https://www.youtube.com/live/{self.video_id}",
            f"https://www.youtube-nocookie.com/embed/{self.video_id}?start=10",
            f"http://youtube.com/v/{self.video_id}",
        ):
            with self.subTest(source=source):
                self.assertEqual(normalize_youtube_video(source, urlsplit(source)), self.canonical)

    def test_only_unambiguous_single_video_links_are_normalized(self):
        for source in (
            "https://www.youtube.com/playlist?list=PL123",
            "https://www.youtube.com/@example/live",
            "https://www.youtube.com/clip/UgkxExample",
            "https://www.youtube.com/embed/videoseries?list=PL123",
            "https://www.youtube-nocookie.com/embed/videoseries/?list=PL123",
            f"https://www.youtube.com/watch?v={self.video_id}&v=ABCDEFGHIJK",
            f"https://www.youtube.com/watch?v={self.video_id}&v=",
            "https://www.youtube.com/watch?v=short",
            f"https://youtu.be/{self.video_id}/extra",
            f"https://youtube.com.example.org/shorts/{self.video_id}",
        ):
            with self.subTest(source=source):
                self.assertEqual(normalize_youtube_video(source, urlsplit(source)), source)

    @patch("downloader.direct_info")
    @patch("downloader.PublicDownloader")
    @patch("downloader.public_url")
    def test_wrapped_embed_uses_the_normalized_url_for_analysis_and_later_download(self, validate, downloader, direct):
        extract = downloader.return_value.__enter__.return_value
        extract.extract_info.return_value = {"title": "Example"}
        extract.process_ie_result.return_value = {"title": "Example", "formats": [
            {"url": "https://example.org/example.mp4", "format_id": "18", "ext": "mp4", "vcodec": "h264", "acodec": "aac"},
        ]}
        source = f"https://www.youtube-nocookie.com/embed/{self.video_id}?si=share"
        result = inspect_link(f"sfrom.net/{source}")
        validate.assert_called_once_with(self.canonical)
        extract.extract_info.assert_called_once_with(self.canonical, download=False, process=False)
        direct.assert_not_called()
        self.assertEqual(result["_url"], self.canonical)
