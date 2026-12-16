"""Use sizes and download permissions published on a public Flickr album page."""

import json
import re
from urllib.parse import urljoin, urlsplit

from converter import MediaError


def public_album_page(body, url, album_id, max_photos):
    text = body.decode("utf-8", errors="replace")
    marker = re.search(r'\bmodelExport\s*:\s*(?=\{)', text)
    if marker is None:
        raise MediaError("No public album details were found on Flickr. Check access without signing in.")
    try:
        exported = json.JSONDecoder().raw_decode(text, marker.end())[0]
        models, legend = exported["main"], exported["legend"]
        album = next(item["data"] for item in models["set-models"] if str(item["data"].get("id")) == album_id)
        count = int(album["photoCount"])
        if count > max_photos:
            raise MediaError(f"The album has more than {max_photos} photos.")
        if album["canDownload"] is not True:
            raise MediaError("The owner has disabled downloads for this Flickr album.")
        if int(album.get("publicPhotosCount", count)) < count:
            raise MediaError("Some photos in this Flickr album require sign-in.")
        page = album["photoPageList"]["data"]
        images = []
        for item in page["_data"]:
            photo = resolve(item["data"], models, legend)
            if photo.get("media") == "video" or photo.get("mediaType") == "video":
                continue
            engagement = resolve(photo["engagement"]["data"], models, legend)
            if engagement.get("canDownload") is not True:
                raise MediaError("Some photos in this Flickr album cannot be downloaded.")
            sizes = resolve(photo["sizes"]["data"], models, legend)
            source = download_size(sizes, models, legend, url)
            if source is None:
                raise MediaError("Flickr did not provide a downloadable size for one photo.")
            images.append((str(photo["id"]), source))
    except (ValueError, KeyError, TypeError, IndexError, AttributeError, StopIteration) as exc:
        raise MediaError("Could not read every photo on the Flickr page.") from exc
    title = album.get("title")
    return title if isinstance(title, str) and title else "Flickr photo album", count, images


def resolve(item, models, legend):
    if isinstance(item, str) and re.fullmatch(r"~\d+", item):
        target = models
        for part in legend[int(item[1:])]:
            target = target[int(part)] if isinstance(target, list) else target[part]
        return target
    return item


def download_size(sizes, models, legend, base):
    choices = []
    for label, model in sizes.items():
        if label == "o":
            continue
        size = resolve(model["data"], models, legend)
        width, height = int(size["width"]), int(size["height"])
        path = size.get("url") or size.get("displayUrl") or ""
        if not path or not 1 <= min(width, height) <= max(width, height) <= 1024:
            continue
        url = urljoin(base, path)
        parts = urlsplit(url)
        domain = parts.hostname or ""
        if parts.scheme == "https" and domain.endswith(".staticflickr.com"):
            choices.append((width * height, url))
    return max(choices)[1] if choices else None
