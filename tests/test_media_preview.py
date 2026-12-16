import io
import unittest
from unittest.mock import patch

import requests

from converter import MediaError
from downloader import inspect_link
from media_preview import remote_preview


def upstream(url, body, content_type, status=200, **headers):
    response = requests.Response()
    response.url = url
    response.status_code = status
    response.headers.update({"Content-Type": content_type, **headers})
    response.raw = io.BytesIO(body)
    return response


class YandexStreamTest(unittest.TestCase):
    url = "https://strm-test.strm.yandex.net/music-v2/raw/ysign1=test/0/1/opaque/aac192-mp4"

    @patch("downloader.public_url")
    @patch("downloader.open_url")
    def test_signed_aac_is_recognized_from_its_container_and_suffix(self, request, validate):
        request.return_value = upstream(self.url, b"\x00\x00\x00\x18ftypM4A ", "application/octet-stream",
                                        206, **{"Content-Range": "bytes 0-11/1234"})
        result = inspect_link(self.url)
        self.assertEqual(result["_direct"], {"url": self.url, "ext": "m4a", "kind": "audio"})
        self.assertEqual(result["formats"]["audio"][0]["audio_kbps"], 192)
        self.assertEqual(result["size"], 1234)
        self.assertEqual(request.call_args.args[2], self.url)
        validate.assert_called_once_with(self.url)

    @patch("downloader.public_url")
    @patch("downloader.open_url")
    def test_encrypted_path_and_expired_link_are_rejected(self, request, _):
        with self.assertRaises(MediaError):
            inspect_link(self.url.replace("/raw/", "/encraw/"))
        request.assert_not_called()
        request.return_value = upstream(self.url, b"expired", "text/plain", 403)
        with self.assertRaisesRegex(MediaError, "expired"):
            inspect_link(self.url)


class PreviewRangeTest(unittest.TestCase):
    asset = {"url": "https://example.com/audio", "kind": "audio", "ext": "m4a"}

    @patch("media_preview.open_url")
    def test_audio_range_uses_declared_type_for_binary_source(self, request):
        request.return_value = upstream(self.asset["url"], b"1234", "application/octet-stream", 206,
                                        **{"Content-Range": "bytes 3-6/100", "Content-Length": "4"})
        response = remote_preview(self.asset, "bytes=3-6")
        self.assertEqual(response.status_code, 206)
        self.assertEqual(response.mimetype, "audio/mp4")
        self.assertEqual(response.headers["Content-Range"], "bytes 3-6/100")
        self.assertEqual(response.get_data(), b"1234")

    @patch("media_preview.open_url")
    def test_html_is_not_served_as_a_preview(self, request):
        request.return_value = upstream(self.asset["url"], b"<html>", "text/html")
        with self.assertRaises(MediaError):
            remote_preview(self.asset, None)
