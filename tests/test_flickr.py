import json
import unittest

from converter import MediaError
from flickr_albums import public_album_page


class AlbumPermissions(unittest.TestCase):
    def page(self, permitted=True, visible=1):
        album_url = "https://www.flickr.com/photos/example/albums/123/"
        options = {
            "o": {"data": {"width": 900, "height": 600, "url": "//live.staticflickr.com/example_o.jpg"}},
            "l": {"data": {"width": 1024, "height": 680, "url": "//live.staticflickr.com/example_b.jpg"}},
            "k": {"data": {"width": 2048, "height": 1360, "url": "//live.staticflickr.com/example_k.jpg"}},
        }
        photo = {"id": "456", "engagement": {"data": {"canDownload": permitted}}, "sizes": {"data": options}}
        album = {"id": "123", "title": "Open album", "photoCount": 1, "publicPhotosCount": visible,
                 "canDownload": True, "photoPageList": {"data": {"_data": [{"data": photo}]}}}
        model = {"main": {"set-models": [{"data": album}]}, "legend": []}
        return public_album_page(f"modelExport: {json.dumps(model)}".encode(), album_url, "123", 500)

    def test_selects_public_size_once_and_respects_photo_permissions(self):
        self.assertEqual(self.page(), ("Open album", 1, [("456", "https://live.staticflickr.com/example_b.jpg")]))
        with self.assertRaises(MediaError):
            self.page(permitted=False)
        with self.assertRaises(MediaError):
            self.page(visible=0)
