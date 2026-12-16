import unittest
from unittest.mock import patch

from downloader import search_youtube
from yandex_catalog import YandexCatalogPage


class PublishedAudio(unittest.TestCase):
    def test_catalog_uses_the_visible_mix_and_public_track_links(self):
        markup = '''<meta property="og:title" content="So Heavy I Fell Through the Earth">
        <h1>So Heavy I Fell Through the Earth <span class="other PageHeaderTitle_version__example">Algorithm Mix</span></h1>
        <div class="Meta_root__example"><a aria-label="Трек First version" href="/track/1">First</a>
        <a aria-label="Артист Example artist" href="/artist/9">Example artist</a></div>
        <a aria-label="Трек Duplicate" href="/album/2/track/1">Same</a>
        <a aria-label="Трек Other" href="https://example.test/track/2">Other</a>'''
        page = YandexCatalogPage(markup, "https://music.yandex.ru/album/9881481/track/62579582")
        self.assertEqual(page.full_title, "So Heavy I Fell Through the Earth (Algorithm Mix)")
        self.assertEqual(list(page.tracks.values()), [{"title": "First version", "url": "https://music.yandex.ru/track/1",
                                                       "artist": "Example artist"}])

    def test_only_explicit_download_links_are_used(self):
        markup = '<audio src="/preview.mp3"></audio><a href="/song.flac" download>Download</a>'
        page = YandexCatalogPage(markup, "https://music.yandex.ru/track/1")
        self.assertEqual(page.downloads, ["https://music.yandex.ru/song.flac"])

    @patch("downloader.PublicDownloader")
    @patch("downloader.YTMusic")
    def test_youtube_alternatives_rank_the_matching_version_first(self, music, youtube):
        music.return_value.search.return_value = [
            {"videoId": "abcdefghijk", "title": "Example (Acoustic)", "artists": [{"name": "Artist"}], "duration": "3:15"},
            {"videoId": "lmnopqrstuv", "title": "Example", "artists": [{"name": "Artist"}],
             "duration_seconds": 203, "album": {"name": "Original Album"}},
            {"videoId": "ZYXWVUTSRQP", "title": "Example", "artists": [{"name": "Cover Artist"}], "duration_seconds": 201},
        ]
        youtube.return_value.__enter__.return_value.extract_info.return_value = {"entries": []}
        result = search_youtube("Example Artist", reference={"title": "Example", "artist": "Artist", "duration": 202})
        best, acoustic, cover = result["results"]
        self.assertEqual(result["source"], "YouTube Music / YouTube")
        self.assertEqual((best["album"], best["seconds"], best["match"]), ("Original Album", 203, "Title and artist match"))
        self.assertEqual(acoustic["match"], "Different version · Different duration")
        self.assertEqual(cover["match"], "Related result")
