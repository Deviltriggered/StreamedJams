"""Serve browser previews from inspected media without exposing upstream URLs."""

import re

import requests
from flask import Response

from converter import MediaError
from downloader import commons_session, commons_throttle, open_url
from social_sources import social_session

MIME_TYPES = {
    "audio": {"m4a": "audio/mp4", "mp3": "audio/mpeg", "aac": "audio/aac", "wav": "audio/wav",
              "ogg": "audio/ogg", "opus": "audio/ogg", "flac": "audio/flac"},
    "video": {"mp4": "video/mp4", "m4v": "video/mp4", "webm": "video/webm"},
    "image": {"jpg": "image/jpeg", "jpeg": "image/jpeg", "png": "image/png", "webp": "image/webp",
              "avif": "image/avif", "gif": "image/gif", "bmp": "image/bmp", "ico": "image/x-icon"},
}
PREVIEW_LIMIT = 16 * 1024 ** 2
OCTET_TYPES = {"", "application/octet-stream", "binary/octet-stream"}


def preview_media(result, choice=None):
    direct = result.get("_direct") or result.get("_playback")
    for collection in ("_vimeo_files", "_social_files", "_published_files"):
        if files := result.get(collection):
            if choice in files:
                direct = files[choice]
            elif collection != "_published_files":
                direct = next((asset for asset in files.values() if asset["ext"] in MIME_TYPES[asset["kind"]]), None)
            break
    if direct and direct["ext"] in MIME_TYPES[direct["kind"]]:
        return {**direct, "_social_context": result["_social_context"]} if "_social_context" in result else direct


def preview_image(result):
    thumbnail = result.get("_poster") or next((choice["thumb"] for choice in result.get("_choices", {}).values()
                                               if "thumb" in choice), None)
    return {"url": thumbnail, "kind": "image"} if thumbnail else None


def remote_preview(asset, byte_range):
    kind = asset["kind"]
    types = MIME_TYPES[kind]
    expected = types.get(asset.get("ext"))
    headers = {"Accept-Encoding": "identity"}
    first = last = None
    if kind != "image" and byte_range:
        match = re.fullmatch(r"bytes=(\d{1,13})-(\d{0,13})", byte_range)
        if not match:
            return Response(status=416)
        first = int(match[1])
        last = min(int(match[2]) if match[2] else first + PREVIEW_LIMIT - 1, first + PREVIEW_LIMIT - 1)
        if last < first:
            return Response(status=416)
        headers["Range"] = f"bytes={first}-{last}"
    try:
        commons = asset.get("publication", {}).get("label") == "Wikimedia Commons"
        client = commons_session() if commons else social_session(asset.get("_social_context"))
        with client as session, open_url(session, "GET", asset["url"], headers=headers,
                                         throttle=commons_throttle if commons else None, progress=lambda _: None) as upstream:
            if upstream.status_code == 416:
                return Response(status=416)
            upstream.raise_for_status()
            if upstream.status_code not in {200, 206} or upstream.headers.get("Content-Encoding", "identity") != "identity":
                raise MediaError("The source did not return a playable preview.")
            mime = upstream.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
            if (mime in OCTET_TYPES or mime == "video/mp4" and expected == "audio/mp4"
                    or mime == "application/ogg" and expected == "audio/ogg"
                    or mime == "audio/x-wav" and expected == "audio/wav"):
                mime = expected
            if mime not in types.values():
                raise MediaError("This media type cannot be previewed in the browser.")
            amount = upstream.headers.get("Content-Length", "")
            if amount.isdecimal() and int(amount) > PREVIEW_LIMIT:
                raise MediaError("This file is too large to preview without range support.")
            body = bytearray()
            for chunk in upstream.iter_content(64 * 1024):
                body.extend(chunk)
                if len(body) > PREVIEW_LIMIT:
                    raise MediaError("This file is too large to preview without range support.")
            response = Response(bytes(body), status=upstream.status_code, mimetype=mime)
            if upstream.status_code == 206:
                content_range = upstream.headers.get("Content-Range", "")
                bounds = re.fullmatch(r"bytes (\d{1,13})-(\d{1,13})/(\d{1,13}|\*)", content_range)
                if (not bounds or int(bounds[2]) - int(bounds[1]) + 1 != len(body)
                        or first is not None and (int(bounds[1]) != first or int(bounds[2]) > last)
                        or bounds[3] != "*" and int(bounds[2]) >= int(bounds[3])):
                    raise MediaError("The source returned an invalid preview range.")
                response.headers["Content-Range"] = content_range
            if upstream.status_code == 206 or upstream.headers.get("Accept-Ranges") == "bytes":
                response.headers["Accept-Ranges"] = "bytes"
            response.headers["Cross-Origin-Resource-Policy"] = "same-origin"
            return response
    except requests.RequestException as exc:
        raise MediaError("The source did not provide a playable preview.") from exc
