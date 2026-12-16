import io
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import MagicMock, patch

import requests

from converter import MediaError
from downloader import direct_info, fetch_direct
from published_recordings import archive_recordings, commons_audio_candidates, find_ccmixter, find_recordings, title_match


class LicensedRecordings(unittest.TestCase):
    def test_archive_requires_the_version_duration_and_an_open_publication(self):
        report = {"metadata": {"identifier": "example", "mediatype": "audio", "title": "Song (Studio Mix)",
                               "creator": "The Artist", "licenseurl": "https://creativecommons.org/licenses/by/4.0/"},
                  "files": [{"name": "Song (Studio Mix).flac", "size": "4096", "length": "02:03.5"},
                            {"name": "Song (Live).mp3", "size": "4096", "length": "02:03.5"},
                            {"name": "Song (Studio Mix).mp3", "size": "4096", "length": "00:30"},
                            {"name": "../Song (Studio Mix).flac", "size": "4096", "length": "02:03.5"}]}
        args = ("example", "Song (Studio Mix)", "The Artist", 125)
        accepted = archive_recordings(report, *args)
        self.assertEqual(len(accepted), 1)
        self.assertEqual(accepted[0]["publication"]["license"], "CC BY 4.0")
        alternate = archive_recordings(report, "example", "Song (Live)", "The Artist", 125)
        self.assertEqual([file["match"] for file in alternate], ["alternate"])
        self.assertFalse(archive_recordings(report, "example", "Different Song (Live)", "The Artist", 125))
        report["metadata"]["access-restricted-item"] = "true"
        self.assertFalse(archive_recordings(report, *args))
        report["metadata"]["access-restricted-item"] = "false"
        report["metadata"]["licenseurl"] = "https://creativecommons.org/licenses/by-nd/4.0/"
        self.assertFalse(archive_recordings(report, *args))
        report["metadata"]["licenseurl"] = "https://creativecommons.org/publicdomain/mark/1.0/"
        self.assertFalse(archive_recordings(report, *args))

    def test_common_version_spellings_match_without_conflating_faster_and_slower(self):
        self.assertEqual(title_match("Scheming Weasel faster", "Scheming Weasel (Faster version)"), "exact")
        self.assertEqual(title_match("Scheming Weasel (Slower)", "Scheming Weasel (Faster)"), "alternate")
        self.assertIsNone(title_match("Scheming Weasel 2", "Scheming Weasel (Faster)"))

    def test_commons_uses_the_current_license_and_only_wikimedia_audio(self):
        info = {"url": "https://upload.wikimedia.org/wikipedia/commons/a/ab/example.ogg", "width": 0, "height": 0,
                "descriptionurl": "https://commons.wikimedia.org/wiki/File:Example.ogg", "duration": 120, "size": 3000000,
                "extmetadata": {"Artist": {"value": "<b>Artist</b>"}, "ObjectName": {"value": "Artist - Example"},
                                "LicenseUrl": {"value": "https://creativecommons.org/licenses/by-sa/4.0/"}}}
        report = {"query": {"pages": [{"videoinfo": [info]}]}}
        files = commons_audio_candidates(report, "Example", "Artist", 120)
        self.assertEqual([f["publication"]["license"] for f in files], ["CC BY-SA 4.0"])
        info["url"] = "https://upload.wikimedia.org.example.org/wikipedia/commons/a/ab/example.ogg"
        self.assertFalse(commons_audio_candidates(report, "Example", "Artist", 120))

    @patch("published_recordings.published_json")
    def test_ccmixter_requires_the_artist_license_duration_and_local_download(self, catalog):
        metadata = {"upload_name": "Airtone Example", "user_real_name": "airtone",
                    "license_url": "http://creativecommons.org/licenses/by/3.0/", "file_page_url": "https://ccmixter.org/files/airtone/123",
                    "files": [{"download_url": "https://ccmixter.org/content/airtone/Example.mp3", "file_rawsize": 2048,
                               "file_format_info": {"media-type": "audio", "ps": "2:00"}}]}
        catalog.return_value = [metadata]
        probe = MagicMock()
        probe.return_value.__enter__.return_value.status_code = 403
        results = find_ccmixter("Airtone Example", "airtone", 120, probe, lambda *_: None)
        self.assertEqual([f["publication"]["label"] for f in results], ["ccMixter"])
        self.assertFalse(results[0]["publication"]["downloadable"])
        metadata["files"][0]["file_is_remote"] = 1
        self.assertFalse(find_ccmixter("Airtone Example", "airtone", 120, probe, lambda *_: None))

    @patch("published_recordings.find_archive_recordings")
    @patch("published_recordings.incompetech_recording", side_effect=MediaError("HTTP 403"))
    def test_publisher_denial_does_not_trigger_archive_fallback(self, _publisher, archive):
        track = {"title": "Example", "artist": "Kevin MacLeod", "duration": 125}
        with self.assertRaisesRegex(MediaError, "403"):
            find_recordings(track, None, None, lambda *_: None)
        archive.assert_not_called()


class DirectTransfer(unittest.TestCase):
    @staticmethod
    def response(status, content=b"", length=None):
        response = requests.Response()
        response.url = "https://example.com/song.mp3"
        response.status_code = status
        response.raw = io.BytesIO(content)
        response.headers["Content-Length"] = str(len(content) if length is None else length)
        return response

    @patch("downloader.open_url")
    def test_retry_replaces_partial_bytes_and_preserves_a_complete_file(self, network):
        network.side_effect = [self.response(200, b"partial", 20), self.response(200, b"complete")]
        with TemporaryDirectory() as work:
            destination = Path(work) / "song.mp3"
            fetch_direct("https://example.com/song.mp3", destination, lambda *_: None)
            self.assertEqual(destination.read_bytes(), b"complete")
            self.assertFalse(destination.with_suffix(".mp3.part").exists())
        self.assertEqual(network.call_count, 2)

    @patch("downloader.open_url")
    def test_access_denial_during_probe_stops_before_get(self, network):
        network.return_value = self.response(403)
        with self.assertRaisesRegex(MediaError, "403"):
            direct_info("https://example.com/song.mp3")
        network.assert_called_once()
        self.assertEqual(network.call_args.args[1], "HEAD")
