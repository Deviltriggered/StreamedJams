import shutil
import subprocess
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from zipfile import ZipFile

from downloader import download_yandex_collection, inspect_link
from music_tags import source_payload, tag_audio


class YandexCollectionTest(unittest.TestCase):
    @patch("downloader.public_url")
    @patch("downloader.public_document")
    def test_public_playlist_order_keeps_repeated_tracks(self, document, _public_url):
        url = "https://music.yandex.ru/playlists/1c29b948-4aa4-27aa-920f-4a445c67d6b9"
        rows = "".join(f'<div class="Meta_root__test"><a href="/album/1/track/{id_}" aria-label="Track {title}">'
                       f'{title}</a></div>' for id_, title in ((2, "Second"), (3, "Third"), (2, "Second")))
        document.return_value = url, (
            f'<a href="/track/8" aria-label="Track Outside">Outside</a>'
            f'<script type="application/ld+json">{{"@type":"MusicPlaylist","url":"{url}","numTracks":10}}</script>'
            f'{rows}'
        ).encode()
        result = inspect_link(url)["music_collection"]
        self.assertEqual([(row["position"], row["title"]) for row in result["tracks"]],
                         [(1, "Second"), (2, "Third"), (3, "Second")])
        self.assertEqual(result["total"], 10)

    @unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg is required")
    @patch("downloader.find_recordings")
    @patch("downloader.inspect_yandex_music")
    @patch("downloader.download")
    def test_zip_includes_lyrics_and_skips_different_recording(self, download, inspect, find):
        inspect.side_effect = [
            {"formats": {"audio": [{"key": "0"}]}, "_music_tags": {"artist": "Artist"}},
            {"formats": {}, "can_find_recording": True},
        ]
        find.return_value = {"formats": {"audio": [{"key": "0"}]}, "_published_files": {"0": {"match": "alternate"}}}
        tracks = [{"position": position, "title": title, "url": f"https://music.yandex.ru/track/{position}"}
                  for position, title in [(2, "Song"), (4, "Alternate")]]
        lyrics = "[00:00.250]A test lyric"

        def audio(_info, _mode, _key, directory, *_args, **_kwargs):
            path = directory / "input.mp3"
            subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "sine", "-t", "1", str(path)],
                           check=True, capture_output=True)
            tag_audio(path, {"title": "Song"}, lyrics=lyrics)
            return path

        download.side_effect = audio
        with TemporaryDirectory() as work:
            path, saved = download_yandex_collection({"music_collection": {"type": "playlist"}},
                                                     tracks, "original", Path(work), lambda *_: None)
            self.assertEqual(saved, 1)
            self.assertEqual(download.call_count, 1)
            with ZipFile(path) as archive:
                self.assertEqual(archive.namelist(), ["002 Song.mp3", "002 Song.lrc", "tracks.txt"])
                self.assertEqual(archive.read("002 Song.lrc").decode(), lyrics)
                self.assertIn("004 Alternate", archive.read("tracks.txt").decode())
                self.assertEqual(source_payload(Path(archive.extract("002 Song.mp3", work)))[0], lyrics)
