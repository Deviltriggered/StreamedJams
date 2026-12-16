"""Resolve public media links and download the selected source streams."""

import ipaddress
import json
import os
import re
import socket
import subprocess
import sys
import time
from contextlib import nullcontext
from functools import partial
from html import unescape
from html.parser import HTMLParser
from itertools import islice
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import parse_qsl, quote, unquote, urlencode, urljoin, urlsplit, urlunsplit
from zipfile import ZipFile

import requests
from PIL import Image, UnidentifiedImageError
from yt_dlp import YoutubeDL
from yt_dlp.utils import DownloadError
from ytmusicapi import YTMusic
from ytmusicapi.exceptions import YTMusicError

from aria2_transfer import MIN_PARALLEL_BYTES, try_aria2
from converter import MAX_BYTES, MediaError, convert, inspect_file, options, require_tools, run_ffmpeg
from flickr_albums import public_album_page
from http_limits import DownloadThrottle, check_download_access
from music_tags import cover_art, jpeg_cover, source_payload, tag_audio, timed_lines
from published_recordings import clean_title, credited, duration_seconds, find_recordings, title_match, verify_recording
from social_sources import TIKTOK_PATH, instagram_post, social_session, tiktok_post
from yandex_catalog import (
    MUSIC_DOMAINS, MUSIC_HOST, USER_PLAYLIST_PATH, YandexCatalogPage, collection_type, yandex_track_id,
)
from spotify_source import inspect_spotify
from streamedjams_config import APP_NAME, setting

# The embedded downloader uses the bundled extractors, independent of user-level plugin directories.
os.environ["YTDLP_NO_PLUGINS"] = "1"

IMAGE_SUFFIX = {"jpg", "jpeg", "png", "webp", "gif", "bmp", "tiff", "tif", "avif", "ico"}
AUDIO_SUFFIX = {"mp3", "m4a", "aac", "opus", "ogg", "wav", "flac", "aiff"}
VIDEO_SUFFIX = {"mp4", "webm", "mkv", "mov", "m4v", "avi", "flv", "wmv", "mpg", "mpeg", "ts"}
MIME_EXT = {
    "image/jpeg": "jpg", "image/png": "png", "image/webp": "webp", "image/gif": "gif",
    "image/bmp": "bmp", "image/tiff": "tiff", "image/avif": "avif", "image/x-icon": "ico",
    "audio/mpeg": "mp3", "audio/mp4": "m4a", "audio/aac": "aac", "audio/ogg": "ogg",
    "audio/opus": "opus", "audio/wav": "wav", "audio/x-wav": "wav", "audio/flac": "flac",
    "audio/aiff": "aiff", "video/mp4": "mp4", "video/webm": "webm", "video/quicktime": "mov",
    "video/x-matroska": "mkv", "video/x-msvideo": "avi", "video/mpeg": "mpeg", "video/mp2t": "ts",
}
YOUTUBE_DOMAINS = ("youtube.com", "youtu.be", "youtube-nocookie.com")
YOUTUBE_VIDEO_ID = r"[A-Za-z0-9_-]{11}"
PLATFORMS = (*YOUTUBE_DOMAINS, "vimeo.com", "vk.com", "vk.ru", "vkvideo.ru", "rutube.ru")
SOCIAL_DOWNLOADS = {
    "instagram.com": ("Instagram", "Open the Reel in the app, then choose Share → Download if that option is available."),
    "tiktok.com": ("TikTok", "Open the post in the app, then choose Share → Save video or Save photo if available."),
}
VIMEO_FILE = re.compile(r"/progressive_redirect/download/([0-9]+)/")
VIMEO_HELP = ("Open the Vimeo page. If the creator enabled downloads, "
              "copy a direct link from the available files.")
VK_HOSTS = ("vk.com", "vk.ru", "vkvideo.ru")
FLICKR_DOMAIN = "flickr.com"
COMMONS_DOMAIN = "commons.wikimedia.org"
YANDEX_STREAM_DOMAIN = "strm.yandex.net"
YANDEX_RAW_AUDIO = re.compile(r"/music-v2/raw/[^/]+(?:/[^/]+)+/(aac([0-9]{2,3})-mp4|mp3|flac)")
YANDEX_BATCH_LIMIT = 12
YANDEX_BATCH_FORMATS = ("original", "mp3", "m4a", "flac")
MEDIA_SOURCES = (
    ("youtube", "YouTube", "", "Songs, videos and Shorts", "https://www.youtube.com/", YOUTUBE_DOMAINS),
    ("vkvideo", "VK Video", "VK", "Videos and playlists", "https://vkvideo.ru/", VK_HOSTS[2:]),
    ("vk", "VKontakte", "VK", "Videos and photo albums", "https://vk.com/", VK_HOSTS[:2]),
    ("rutube", "Rutube", "R", "Video", "https://rutube.ru/", ("rutube.ru",)),
    ("vimeo", "Vimeo", "v", "Creator-approved downloads", "https://vimeo.com/", ("vimeo.com",)),
    ("flickr", "Flickr", "F", "Public photo albums", "https://www.flickr.com/", (FLICKR_DOMAIN,)),
    ("commons", "Wikimedia Commons", "WC", "Open-licensed photo categories", f"https://{COMMONS_DOMAIN}/", (COMMONS_DOMAIN,)),
    ("instagram", "Instagram", "IG", "Public photos and allowed downloads", "https://www.instagram.com/", ("instagram.com",)),
    ("tiktok", "TikTok", "TT", "Creator-enabled downloads", "https://www.tiktok.com/", ("tiktok.com",)),
    ("yandex-music", "Yandex Music", "YM", "Tracks, albums and playlists", "https://music.yandex.ru/", (*MUSIC_DOMAINS, YANDEX_STREAM_DOMAIN)),
    ("spotify", "Spotify", "SP", "Track metadata and search", "https://open.spotify.com/", ("open.spotify.com",)),
)
VK_VIDEO = re.compile(r"(?:live|clip)(-?\d+(?:_\d+)?)(?=$|/)")
VK_ALBUM = re.compile(r"(album-?\d+_\d+)(?=$|/)")
VK_PLAYLIST = re.compile(r"/(?:video/)?playlist/(-?\d+_-?\d+)/?")
SAVEFROM_PREFIX = re.compile(r"^(?:https?://)?(?:(?:[a-z0-9-]+\.)*savefrom\.net|sfrom\.net)/", re.I)
MAX_ALBUM_PHOTOS = 500
MAX_PLAYLIST_VIDEOS = 50
TRANSIENT_HTTP = {408, 500, 502, 503, 504}
flickr_throttle = DownloadThrottle("Flickr")
commons_throttle = DownloadThrottle("Wikimedia Commons", spacing=6)


def domain_is(host, domains):
    return any(host == domain or host.endswith("." + domain) for domain in domains)


def unwrap_savefrom(url):
    wrapper = SAVEFROM_PREFIX.match(url) if isinstance(url, str) else None
    if not wrapper:
        return url
    if len(url) > 8192:
        raise MediaError("The link is too long.")
    remainder = url[wrapper.end():]
    if remainder.lower().startswith(("https://", "http://")):
        candidate = remainder
    else:
        parts = urlsplit(url if "://" in wrapper[0] else "https://" + url)
        params = parse_qsl(parts.query) + parse_qsl(parts.fragment)
        matches = [value for key, value in params if key == "url"]
        candidate = matches[0] if len(matches) == 1 else ""
    if (not candidate.lower().startswith(("https://", "http://"))
            or SAVEFROM_PREFIX.match(candidate)):
        raise MediaError("A SaveFrom link must contain one original HTTP or HTTPS address.")
    return candidate


def normalize_youtube_video(url, parts):
    host = parts.hostname.removesuffix(".")
    path = parts.path.removesuffix("/")
    if path == "/embed/videoseries":
        return url
    if host in {"youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com"}:
        if path in {"/watch", "/watch_popup"}:
            ids = [value for key, value in parse_qsl(parts.query, keep_blank_values=True) if key == "v"]
            if len(ids) == 1 and re.fullmatch(YOUTUBE_VIDEO_ID, ids[0]):
                return f"https://www.youtube.com/watch?v={ids[0]}"
            return url
        prefix = r"/(?:shorts|live|embed|v|e)"
    elif host in {"youtu.be", "www.youtu.be"}:
        prefix = ""
    elif host in {"youtube-nocookie.com", "www.youtube-nocookie.com"}:
        prefix = "/embed"
    else:
        return url
    match = re.fullmatch(rf"{prefix}/({YOUTUBE_VIDEO_ID})", path)
    return f"https://www.youtube.com/watch?v={match[1]}" if match else url


def normalize_vk_video(url, parts):
    if not domain_is(parts.hostname, VK_HOSTS):
        return url
    params = parse_qsl(parts.query, keep_blank_values=True)
    match = VK_VIDEO.fullmatch(unquote(parts.path).rstrip("/").rsplit("/", 1)[-1])
    if match:
        return urlunsplit(parts._replace(path="/video" + match[1]))
    for index, (key, value) in enumerate(params):
        match = VK_VIDEO.match(value.lstrip("/")) if key in {"z", "w"} else None
        if match:
            del params[index]
            return urlunsplit(parts._replace(path="/video" + match[1], query=urlencode(params)))
    fragment = unquote(parts.fragment).lstrip("/")
    match = VK_VIDEO.match(fragment.removeprefix("z=").removeprefix("w="))
    if match:
        return urlunsplit(parts._replace(path="/video" + match[1], fragment=""))
    return url


def vk_playlist_id(parts):
    match = VK_PLAYLIST.fullmatch(unquote(parts.path)) if domain_is(parts.hostname, VK_HOSTS) else None
    return match[1] if match else None


def album_source(parts):
    path = unquote(parts.path).strip("/")
    if domain_is(parts.hostname, VK_HOSTS):
        album = VK_ALBUM.fullmatch(path)
        if not album:
            album = next((match for key, value in parse_qsl(parts.query) if key in {"z", "w"}
                          and (match := VK_ALBUM.match(value.lstrip("/")))), None)
        if album:
            host = "vk.ru" if domain_is(parts.hostname, ("vkvideo.ru",)) else parts.hostname
            return "VKontakte", f"https://{host}/{album[1]}"
    if domain_is(parts.hostname, (FLICKR_DOMAIN,)) and re.fullmatch(r"photos/[^/]+/(?:albums|sets)/\d+", path):
        return "Flickr", urlunsplit(parts._replace(query="", fragment=""))
    return None


def gallery_events(url, *options):
    try:
        result = subprocess.run(
            [sys.executable, "-X", "utf8", "-m", "gallery_dl", "--config-ignore", "--no-input",
             "--retries", "1", "--http-timeout", "15", "--range", f"1-{MAX_ALBUM_PHOTOS + 1}",
             *options, "--dump-json", "--", url],
            capture_output=True, encoding="utf-8", errors="replace", timeout=150,
        )
        events = json.loads(result.stdout)
    except subprocess.TimeoutExpired as exc:
        raise MediaError("The photo list took too long to load. Try again.") from exc
    except (OSError, ValueError) as exc:
        raise MediaError("Could not read the album. Check the public URL and photo permissions.") from exc
    if result.returncode:
        raise MediaError("Check whether the album opens without signing in.")
    return events


def commons_session():
    session = requests.Session()
    contact = setting("WIKIMEDIA_CONTACT", "local Wikimedia Commons exporter")
    session.headers["User-Agent"] = f"{APP_NAME}/1.0 ({contact}) Python-requests/{requests.__version__}"
    return session


def commons_pages(name, progress):
    params = {"action": "query", "format": "json", "formatversion": 2, "generator": "categorymembers",
              "gcmtitle": "Category:" + name.replace("_", " "), "gcmtype": "file", "gcmlimit": 50,
              "prop": "imageinfo", "iiprop": "url|mime|extmetadata", "iilimit": 1,
              "iiextmetadatafilter": "LicenseShortName|LicenseUrl|Artist"}
    pages = {}
    cursor = {}
    with commons_session() as session:
        while True:
            try:
                with open_url(session, "GET", f"https://{COMMONS_DOMAIN}/w/api.php", params={**params, **cursor},
                              throttle=commons_throttle, progress=lambda note: progress(None, note)) as response:
                    response.raise_for_status()
                    report = response.json()
            except (requests.RequestException, ValueError) as exc:
                raise MediaError("Could not read the public category from Wikimedia Commons.") from exc
            if not isinstance(report, dict) or report.get("error"):
                raise MediaError("Wikimedia Commons could not list this category.")
            pages.update((page["pageid"], page) for page in report.get("query", {}).get("pages", []) if "pageid" in page)
            if len(pages) > MAX_ALBUM_PHOTOS:
                raise MediaError(f"The category has more than {MAX_ALBUM_PHOTOS} files. Choose a smaller category.")
            next_cursor = report.get("continue")
            if not next_cursor:
                return sorted(pages.values(), key=lambda page: page.get("index", 0))
            if next_cursor == cursor:
                raise MediaError("Wikimedia Commons repeated a page of category results.")
            cursor = next_cursor


def inspect_commons(parts, progress=lambda *_: None):
    path = unquote(parts.path)
    name = path.removeprefix("/wiki/Category:")
    if path == name or not name.strip(" _"):
        raise MediaError("Use a Wikimedia Commons Category: link to download photos as a ZIP.")
    photos = []
    credits = []
    for page in commons_pages(name, progress):
        images = page.get("imageinfo") or []
        if not images or not images[0].get("url"):
            continue
        metadata = images[0]
        file_url = metadata["url"]
        link = urlsplit(file_url)
        if (link.scheme != "https" or link.hostname != "upload.wikimedia.org" or link.username is not None
                or Path(unquote(link.path)).suffix.lower().lstrip(".") not in IMAGE_SUFFIX):
            continue
        fields = metadata.get("extmetadata") or {}
        license_name = fields.get("LicenseShortName", {}).get("value") or ""
        if not re.fullmatch(r"(?:CC BY(?:-SA)?(?: \d+(?:\.\d+)?)?|CC0(?: \d+(?:\.\d+)?)?|Public domain)",
                            license_name.strip(), re.IGNORECASE):
            continue
        title = page["title"]
        author = unescape(re.sub(r"<[^>]*>", "", fields.get("Artist", {}).get("value", ""))).strip()
        photos.append((file_url,))
        credits.append({"title": title, "creator": author, "license": license_name,
                        "license_url": fields.get("LicenseUrl", {}).get("value"),
                        "source": f"https://{COMMONS_DOMAIN}/wiki/{quote(title)}"})
    if not photos:
        raise MediaError("This category contains no supported images with clearly identified open licenses.")
    return {"title": name.replace("_", " "), "source": "Wikimedia Commons", "photo_count": len(photos),
            "formats": {"album": [{"key": "0", "label": "Open-licensed photos and credits", "ext": "zip", "size": None}]},
            "_photos": photos, "_credits": credits}


def inspect_album(source, url):
    events = gallery_events(url)
    album = {}
    photos = []
    for event in events:
        if not isinstance(event, list) or not event:
            continue
        if event[0] == 2 and len(event) == 2:
            album = event[1].get("album") or album
        if event[0] == 3 and len(event) == 3:
            photo_url, metadata = event[1:]
            album = metadata.get("album") or album
            rights = metadata.get("actions") or {}
            if rights.get("download") in (False, 0, "0") or metadata.get("can_download") in (False, 0, "0"):
                raise MediaError("The owner restricted some photos, so a complete album download is unavailable.")
            if metadata.get("media", "photo") == "photo":
                candidates = [photo_url]
                if source == "VKontakte":
                    candidates = [metadata.get("w_src"), photo_url, metadata.get("z_src"),
                                  metadata.get("y_src"), metadata.get("x_src"), metadata.get("base_src")]
                links = tuple(dict.fromkeys(url for url in candidates if isinstance(url, str)
                                            and url.startswith(("https://", "http://"))))
                if links:
                    photos.append(links)
    expected = album.get("count") or album.get("photos")
    if len(photos) > MAX_ALBUM_PHOTOS or (str(expected).isdecimal() and int(expected) > MAX_ALBUM_PHOTOS):
        raise MediaError(f"The album has more than {MAX_ALBUM_PHOTOS} photos.")
    if not photos or (str(expected).isdecimal() and int(expected) != len(photos)):
        raise MediaError("Could not retrieve all photos. Check that the album is accessible and try again.")
    return {"title": album.get("name") or album.get("title") or "Photo album",
            "source": source, "photo_count": len(photos), "_photos": photos,
            "formats": {"album": [{"key": "0", "label": "Entire album", "ext": "zip", "size": None}]}}


def parse_http_url(url):
    try:
        if not isinstance(url, str) or not 1 <= len(url) <= 8192 or re.search(r"[\s\\\x00-\x1f]", url):
            raise ValueError
        parts = urlsplit(url)
        if (parts.scheme not in {"https", "http"} or not parts.hostname or parts.username is not None
                or parts.port not in (None, 80, 443)):
            raise ValueError
    except ValueError as exc:
        raise MediaError("Enter a public HTTP or HTTPS link.") from exc
    return parts


def public_url(url):
    parts = parse_http_url(url)
    try:
        addresses = socket.getaddrinfo(parts.hostname, None, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise MediaError("Could not resolve the host. Check the link and connection.") from exc
    if not addresses or any(not ipaddress.ip_address(a[4][0]).is_global for a in addresses):
        raise MediaError("The downloader accepts links to public servers only.")
    return parts


def open_url(session, method, url, *, throttle=None, progress=None, **kwargs):
    for _ in range(6):
        public_url(url)

        def send():
            return session.request(method, url, allow_redirects=False, stream=True, timeout=(8, 20), **kwargs)

        response = throttle.request(send, progress) if throttle else send()
        if not response.is_redirect:
            return response
        url = urljoin(url, response.headers["Location"])
        response.close()
    raise MediaError("The server redirected the link too many times.")


def direct_info(url):
    with requests.Session() as session:
        try:
            with open_url(session, "HEAD", url, headers={"Accept-Encoding": "identity"}) as response:
                check_download_access(response)
                if response.ok:
                    data = parse_direct(response)
                    if data:
                        return data
        except requests.Timeout:
            pass
        with open_url(session, "GET", url, headers={"Range": "bytes=0-0", "Accept-Encoding": "identity"}) as response:
            check_download_access(response)
            if response.ok:
                return parse_direct(response)
    return None


def inspect_yandex_stream(url, parts):
    if parts.scheme != "https" or not YANDEX_RAW_AUDIO.fullmatch(parts.path):
        raise MediaError("Use a valid HTTPS link to an unencrypted AAC, MP3 or FLAC file from Yandex Music.")
    try:
        with requests.Session() as session, open_url(
            session, "GET", url, headers={"Range": "bytes=0-63", "Accept-Encoding": "identity"}
        ) as response:
            if response.status_code in {401, 403, 404, 410}:
                raise MediaError(f"Yandex Music refused the file (HTTP {response.status_code}). The signed link may have expired.")
            check_download_access(response)
            response.raise_for_status()
            head = response.raw.read(64)
            final = urlsplit(response.url)
            match = YANDEX_RAW_AUDIO.fullmatch(final.path)
            if (response.status_code not in {200, 206} or not match
                    or final.scheme != "https" or not domain_is(final.hostname, (YANDEX_STREAM_DOMAIN,))):
                raise MediaError("Yandex Music did not return a readable audio file.")
            ext = "m4a" if match[2] else match[1]
            readable = {"m4a": head[4:8] == b"ftyp", "flac": head.startswith(b"fLaC"),
                        "mp3": head.startswith(b"ID3") or len(head) > 1 and head[0] == 255 and head[1] & 0xE0 == 0xE0}
            if not readable[ext]:
                raise MediaError("Yandex Music did not return a readable audio file.")
            result = parse_direct(response, ext=ext)
            result.update(title="Yandex Music audio", source="Yandex Music")
            if match[2]:
                result["formats"]["audio"][0].update(audio_kbps=int(match[2]), bitrate_estimated=True)
            return result
    except requests.RequestException as exc:
        raise MediaError("Yandex Music did not provide the file. The signed link may have expired.") from exc


def public_document(url, *, flickr_progress=None, session=None):
    with (nullcontext(session) if session else requests.Session()) as client, open_url(
        client, "GET", url, throttle=flickr_throttle if flickr_progress is not None else None, progress=flickr_progress,
    ) as response:
        response.raise_for_status()
        body = bytearray()
        for chunk in response.iter_content(64 * 1024):
            body.extend(chunk)
            if len(body) > 4 * 1024 ** 2:
                raise MediaError("The public page exceeds 4 MiB.")
        return response.url, bytes(body)


def inspect_social_post(url, parts, provider, instructions):
    result = {"title": provider, "source": provider, "formats": {}, "guide": {"url": url, "instructions": instructions}}
    context = None
    if provider == "Instagram":
        post = instagram_post(parts)
    else:
        host = parts.hostname
        short_link = host in {"vm.tiktok.com", "vt.tiktok.com"} and re.fullmatch(r"/[A-Za-z0-9]+/?", parts.path)
        full_link = host in {"tiktok.com", "www.tiktok.com", "m.tiktok.com"} and TIKTOK_PATH.fullmatch(parts.path)
        if not (short_link or full_link):
            return result
        try:
            with requests.Session() as session:
                final_url, body = public_document(url, session=session)
                post = tiktok_post(final_url, body)
                # Preserve the anonymous cookies set by this post. Requests applies their own domain and path scopes.
                referer = urlunsplit(urlsplit(final_url)._replace(query="", fragment=""))
                context = {"cookies": session.cookies.copy(), "referer": referer}
        except (requests.RequestException, MediaError, ValueError):
            post = None
    if not post:
        return result
    title, assets = post
    result["title"] = title
    if not assets:
        return result

    result.pop("guide")
    if context:
        result["_social_context"] = context
    formats = result["formats"]
    result["_social_files"] = {}
    for index, asset in enumerate(assets, 1):
        key = str(index)
        kind = asset["kind"]
        label = f"{kind.title()} {index}" if len(assets) > 1 else "Source quality"
        result["_social_files"][key] = {**asset, "title": f"{title} · {label}" if len(assets) > 1 else title}
        for mode in ("video", "silent", "audio") if kind == "video" else ("image",):
            formats.setdefault(mode, []).append({"key": key, "label": label, "ext": asset["ext"], "size": None})
    if len(assets) > 1 and all(asset["kind"] == "image" for asset in assets):
        formats["album"] = [{"key": "0", "label": "Available photos as ZIP", "ext": "zip", "size": None}]
        result["photo_count"] = len(assets)
        result["_photos"] = [(asset["url"],) for asset in assets]
    return result


def inspect_yandex_music(url, parts):
    track = yandex_track_id(parts.path)
    collection = collection_type(parts.path)
    if not track and not collection:
        raise MediaError("Paste a Yandex Music track, public album or playlist link, or a direct audio link.")
    try:
        final_url, body = public_document(url)
        final = urlsplit(final_url)
        same_collection = (collection and collection_type(final.path) == collection
                           and (final.path.rstrip("/") == parts.path.rstrip("/")
                                or USER_PLAYLIST_PATH.fullmatch(parts.path) and final.path.startswith("/playlists/")))
        if (not MUSIC_HOST.fullmatch(final.hostname or "") or not (
                same_collection or track and yandex_track_id(final.path) == track)):
            raise MediaError("Yandex Music redirected away from the requested page.")
        page = YandexCatalogPage(body.decode("utf-8", errors="replace"), final_url)
    except requests.RequestException as exc:
        raise MediaError("Could not read the public Yandex Music page.") from exc
    if collection:
        tracks = page.collection_tracks(collection)[:200]
        if not tracks:
            raise MediaError("The public Yandex Music page did not expose any music tracks.")
        tracks = [{**track, "position": index} for index, track in enumerate(tracks, 1)]
        album_rows = page.album.get("tracks")
        declared = page.playlist.get("numTracks") if collection == "playlist" else (
            len(album_rows) if isinstance(album_rows, list) else None)
        total = max(len(tracks), declared) if type(declared) is int else len(tracks)
        return {
            "title": page.full_title or f"Yandex Music {collection}", "source": "Yandex Music",
            "music_collection": {"type": collection, "tracks": tracks, "total": total, "limit": YANDEX_BATCH_LIMIT},
            "_collection_cover": page.cover,
            "formats": {"playlist": [{"key": ext, "label": "Original audio" if ext == "original" else ext.upper(),
                                      "ext": "zip"} for ext in YANDEX_BATCH_FORMATS]},
        }
    tags = page.tags()
    for link in page.downloads[:8]:
        try:
            target = parse_http_url(link)
            info = (inspect_yandex_stream(link, target) if domain_is(target.hostname, (YANDEX_STREAM_DOMAIN,))
                    else direct_info(link))
        except (requests.RequestException, MediaError):
            continue
        if info and info["_direct"]["kind"] == "audio":
            return {**info, "title": page.full_title or info["title"], "artist": page.artist, "source": "Yandex Music",
                    "music_tags": True, "_music_tags": tags}
    can_find = bool(page.full_title and page.artist and page.duration)
    instructions = ("This track page offers playback. You can look for a separately published copy with an open license."
                    if can_find else "Paste a download link published by the rights holder to save this recording.")
    guide = {"url": url, "instructions": instructions}
    return {"title": page.full_title or "Yandex Music track", "artist": page.artist, "duration": page.duration,
            "source": "Yandex Music", "formats": {}, "guide": guide,
            "can_find_recording": can_find, "can_find_youtube": bool(page.full_title and page.artist), "_music_tags": tags}


def search_yandex(query):
    url = "https://music.yandex.ru/search?" + urlencode({"text": query, "type": "tracks"})
    tracks = []
    try:
        final_url, body = public_document(url)
        if MUSIC_HOST.fullmatch(urlsplit(final_url).hostname or ""):
            page = YandexCatalogPage(body.decode("utf-8", errors="replace"), final_url)
            tracks = list(page.tracks.values())[:10]
    except (requests.RequestException, MediaError):
        pass
    return {"source": "Yandex Music", "results": tracks}


def inspect_flickr(url, progress):
    root = url.rstrip("/")
    album_id = urlsplit(root).path.rsplit("/", 1)[-1]
    photos = {}
    title = "Flickr photo album"

    def notify(label):
        if progress is not None:
            progress(None, label)

    for page in range(1, 21):
        try:
            landed, body = public_document(f"{root}/page{page}/" if page > 1 else root + "/",
                                           flickr_progress=notify)
        except requests.RequestException as exc:
            raise MediaError("Flickr did not provide the album page. Check the public link.") from exc
        if not domain_is(urlsplit(landed).hostname or "", (FLICKR_DOMAIN,)):
            raise MediaError("Flickr redirected the request away from the public album.")
        title, count, entries = public_album_page(body, landed, album_id, MAX_ALBUM_PHOTOS)
        before = len(photos)
        photos.update(entries)
        if count and len(photos) == count:
            return {"title": title, "source": "Flickr", "photo_count": count,
                    "_photos": [(link,) for link in photos.values()],
                    "formats": {"album": [{"key": "0", "label": "Entire album · up to 1024 px", "ext": "zip", "size": None}]}}
        if len(photos) == before or len(photos) > count:
            break
    raise MediaError("Could not retrieve all downloadable photos from Flickr.")


def vimeo_download_link(url, video_id=None):
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    if parts.scheme != "https" or parts.hostname != "player.vimeo.com":
        return False
    match = VIMEO_FILE.match(parts.path)
    return bool(match and (video_id is None or match[1] == video_id))


class VimeoPage(HTMLParser):
    def __init__(self, base, video_id):
        super().__init__()
        self.base = base
        self.video_id = video_id
        self.links = {}
        self.title = None

    def handle_starttag(self, tag, attrs):
        data = dict(attrs)
        if tag == "meta" and data.get("property") == "og:title":
            self.title = data.get("content")
        if tag == "a" and data.get("href"):
            target = urljoin(self.base, data["href"])
            if vimeo_download_link(target, self.video_id):
                self.links[target] = {}


def vimeo_api(video_id, token):
    try:
        response = requests.get(f"https://api.vimeo.com/videos/{video_id}", allow_redirects=False, timeout=(8, 15),
                                headers={"Authorization": f"Bearer {token}"},
                                params={"fields": "name,privacy,download"})
        with response:
            if response.status_code != 200:
                return None, {}
            metadata = response.json()
    except (requests.RequestException, ValueError):
        return None, {}
    privacy = metadata.get("privacy") or {}
    if privacy.get("view") != "anybody" or privacy.get("download") is not True:
        return None, {}
    links = {item["link"]: item for item in metadata.get("download") or []
             if vimeo_download_link(item.get("link") or "", video_id)}
    return metadata.get("name"), links


def inspect_vimeo(url, parts):
    match = re.fullmatch(r"/(?:channels/[\w-]+/|groups/[\w-]+/videos/|video/)?([0-9]+)/?", parts.path)
    if not match or parts.hostname == "player.vimeo.com":
        raise MediaError("Use a public page for a single video on vimeo.com. " + VIMEO_HELP)
    video_id = match[1]
    page = VimeoPage(url, video_id)
    blocked = False
    try:
        with requests.Session() as session, open_url(session, "GET", url) as response:
            blocked = response.status_code in {401, 403, 429}
            landing = urlsplit(response.url)
            if response.ok and landing.hostname in {"vimeo.com", "www.vimeo.com"} and landing.path.rstrip("/").endswith("/" + video_id):
                body = bytearray()
                for chunk in response.iter_content(chunk_size=65536):
                    body.extend(chunk)
                    if len(body) >= 2 * 1024 ** 2:
                        break
                page.feed(body.decode(response.encoding or "utf-8", errors="replace"))
    except requests.RequestException:
        blocked = True
    if token := setting("VIMEO_TOKEN"):
        title, links = vimeo_api(video_id, token)
        page.title = title or page.title
        page.links.update(links)
    if not page.links:
        detail = "Vimeo restricted access to this page. " if blocked else "This page does not offer a download link. "
        raise MediaError(detail + VIMEO_HELP)

    formats = {}
    files = {}
    for link, metadata in list(page.links.items())[:20]:
        try:
            direct = direct_info(link)
        except requests.RequestException:
            continue
        if not direct or "video" not in direct["formats"]:
            continue
        quality = metadata.get("quality")
        width, height = metadata.get("width"), metadata.get("height")
        rendition = re.search(r"/rendition/(\d+p|source)/", urlsplit(link).path)
        label = ("Original file" if quality == "source" or rendition and rendition[1] == "source"
                 else f"{width} × {height}" if width and height else rendition[1] if rendition else "Vimeo file")
        key = str(len(files))
        files[key] = (direct["_direct"], (label == "Original file", height or (
            int(rendition[1][:-1]) if rendition and rendition[1].endswith("p") else 0)))
        for mode, choices in direct["formats"].items():
            formats.setdefault(mode, []).append({**choices[0], "key": key, "label": label})
    for choices in formats.values():
        choices.sort(key=lambda choice: files[choice["key"]][1], reverse=True)
    if not formats:
        raise MediaError("Vimeo did not provide the file. The download link may have expired. " + VIMEO_HELP)
    return {"title": page.title or f"Vimeo video {video_id}", "source": "Vimeo", "formats": formats,
            "_vimeo_files": {key: value[0] for key, value in files.items()}}


def parse_direct(response, *, ext=None):
    mime = response.headers.get("Content-Type", "").split(";")[0].lower()
    filename = Path(unquote(urlsplit(response.url).path)).name
    suffix = Path(filename).suffix.lower().lstrip(".")
    ext = ext or MIME_EXT.get(mime)
    if not ext and mime in {"", "application/octet-stream", "binary/octet-stream"}:
        ext = suffix
    kind = ("image" if ext in IMAGE_SUFFIX else "audio" if ext in AUDIO_SUFFIX else
            "video" if ext in VIDEO_SUFFIX else None)
    if not kind:
        return None
    count = (response.headers.get("Content-Range", "").rsplit("/", 1)[-1]
             if response.status_code == 206 else response.headers.get("Content-Length", ""))
    size = int(count) if count.isdecimal() and not response.headers.get("Content-Encoding") else None
    if size and size > MAX_BYTES:
        raise MediaError("The source file exceeds 2 GiB.")
    modes = {"video": ("video", "silent", "audio"), "audio": ("audio",), "image": ("image",)}[kind]
    return {"title": Path(filename).stem or "Media file", "source": urlsplit(response.url).hostname,
            "size": size,
            "formats": {mode: [{"key": "0", "label": "Source quality", "ext": ext,
                                "size": size if mode == kind else None, "estimate": False}]
                        for mode in modes}, "_direct": {"url": response.url, "ext": ext, "kind": kind}}


class QuietLogger:
    def debug(self, message):
        pass

    def warning(self, message):
        pass

    def error(self, message):
        pass


class PlaylistLogger(QuietLogger):
    unavailable = False

    def debug(self, message):
        if re.search(r"\bSkipping \d+ unavailable videos\b", message):
            self.unavailable = True


class PublicDownloader(YoutubeDL):
    def urlopen(self, req):
        public_url(req if isinstance(req, str) else req.url if hasattr(req, "url") else req.full_url)
        return super().urlopen(req)


def ydl_options():
    return {"quiet": True, "logger": QuietLogger(), "noplaylist": True, "enable_file_urls": False,
            "socket_timeout": 15, "retries": 1, "fragment_retries": 1, "skip_unavailable_fragments": False,
            "extractor_retries": 1, "cachedir": False, "allow_unplayable_formats": False, "extract_flat": "in_playlist",
            "js_runtimes": {"deno": {}}, "max_filesize": MAX_BYTES}


def search_youtube(query, *, reference=None):
    results = {}

    def add(video_id, title, artists, kind, seconds, album=None):
        if not (isinstance(video_id, str) and re.fullmatch(YOUTUBE_VIDEO_ID, video_id) and isinstance(title, str) and title):
            return
        result = {"title": title, "artist": ", ".join(artists), "kind": kind, "seconds": duration_seconds(seconds),
                  "album": album, "url": f"https://www.youtube.com/watch?v={video_id}"}
        rank = 0
        if reference:
            artist = reference["artist"]
            version = title_match(clean_title(title, artist), reference["title"])
            if version and credited(artists, artist):
                result["version_match"] = version
                rank = 4 if version == "exact" else 2
                result["match"] = "Title and artist match" if version == "exact" else "Different version"
                if result["seconds"] and reference.get("duration") and abs(result["seconds"] - reference["duration"]) > 5:
                    result["match"] += " · Different duration"
                    rank -= 1
            else:
                result["match"] = "Related result"
        results.setdefault(video_id, (rank, result))

    try:
        with requests.Session() as session:
            session.request = partial(session.request, timeout=(6, 12))
            music = YTMusic(requests_session=session)
            for item in music.search(query, filter="songs", limit=8):
                names = [artist["name"] for artist in item.get("artists", []) if artist.get("name")]
                add(item.get("videoId"), item.get("title"), names, "Song · YouTube Music",
                    item.get("duration_seconds") or item.get("duration"), (item.get("album") or {}).get("name"))
    except (requests.RequestException, YTMusicError, ValueError):
        pass

    if len(results) < 8:
        try:
            with PublicDownloader({**ydl_options(), "extract_flat": True}) as ydl:
                report = ydl.extract_info(f"ytsearch8:{query}", download=False)
                for item in report.get("entries") or []:
                    if item and item.get("live_status") not in {"is_live", "is_upcoming"}:
                        channel = item.get("channel") or item.get("uploader")
                        add(item.get("id"), item.get("title"), [channel] if channel else [], "Video · YouTube", item.get("duration"))
                    if len(results) == 8:
                        break
        except DownloadError:
            if not results:
                raise MediaError("YouTube search is unavailable. Try again or paste a link.") from None
    rows = sorted(results.values(), key=lambda entry: entry[0], reverse=True)
    result = {"source": "YouTube Music / YouTube" if reference else "YouTube", "results": [row for _, row in rows[:8]]}
    if reference:
        result["search_note"] = ("Results are YouTube uploads. Check the version and permission to download on the source."
                                 if rows else "No matching uploads were found on YouTube Music or YouTube.")
    return result


def extractor_error(exc):
    value = str(exc).lower()
    if "drm" in value or "protected" in value:
        return MediaError("This media is protected by DRM. Choose an accessible source.")
    if "tls fingerprint" in value:
        return MediaError("The platform refused the connection. Use a direct file link if the creator provides one.")
    if any(word in value for word in ("sign in", "login", "private", "age-restricted", "password", "403", "401", "418", "429", "not available", "not a bot")):
        return MediaError("The source restricted access. Check whether it opens without signing in, or try another public link.")
    if "unsupported url" in value:
        return MediaError("This site or link is unsupported. Try a direct media URL.")
    if any(word in value for word in ("timed out", "failed to connect", "unable to download", "network")):
        return MediaError("The site did not respond or the transfer was interrupted. Check your connection and try again.")
    if "requested format" in value:
        return MediaError("The selected track is no longer available. Check the link again.")
    return MediaError("The source did not provide a playable file. Check the link and yt-dlp version.")


def inspect_vk_playlist(url, playlist_id):
    canonical = urlsplit(url)._replace(scheme="https", netloc="vkvideo.ru", path=f"/playlist/{playlist_id}", fragment="")
    logger = PlaylistLogger()
    try:
        with PublicDownloader({**ydl_options(), "noplaylist": False, "playlistend": MAX_PLAYLIST_VIDEOS + 1,
                               "logger": logger}) as ydl:
            data = ydl.extract_info(urlunsplit(canonical), download=False) or {}
            entries = list(islice(data.get("entries") or (), MAX_PLAYLIST_VIDEOS + 1))
    except DownloadError as exc:
        raise extractor_error(exc) from exc
    except (IndexError, KeyError, TypeError) as exc:
        raise MediaError("VK Video did not return the playlist. Check whether it opens without signing in.") from exc
    if len(entries) > MAX_PLAYLIST_VIDEOS:
        raise MediaError(f"The playlist has more than {MAX_PLAYLIST_VIDEOS} videos. Choose a shorter playlist.")
    if not entries:
        raise MediaError("No videos in this playlist are available without signing in.")
    if logger.unavailable:
        raise MediaError("Some playlist videos require sign-in, so a complete ZIP is unavailable.")
    videos = []
    for index, entry in enumerate(entries, 1):
        identifier = entry.get("id") if isinstance(entry, dict) else None
        if not isinstance(identifier, str) or not re.fullmatch(r"-?\d+_\d+", identifier):
            raise MediaError(f"VK Video did not provide video {index}, so a complete playlist download is unavailable.")
        videos.append(f"https://vkvideo.ru/video{identifier}")
    resolutions = [("0", "Best available quality"), *[(str(n), f"Up to {n}p") for n in (720, 480, 360)]]
    return {"title": data.get("title") or f"VK playlist {playlist_id}", "source": "VK Video",
            "video_count": len(videos), "_playlist": videos,
            "formats": {"playlist": [{"key": key, "label": label, "ext": "zip", "size": None}
                                     for key, label in resolutions]}}


def has_stream(fmt, kind):
    return fmt.get(f"{kind}codec") not in (None, "none")


def estimate_size(fmt, duration):
    if fmt.get("filesize"):
        return fmt["filesize"], False
    if fmt.get("filesize_approx"):
        return fmt["filesize_approx"], True
    if duration and fmt.get("tbr"):
        return round(fmt["tbr"] * 1000 * duration / 8), True
    return None, False


def inspect_link(url, *, progress=None):
    url = unwrap_savefrom(url)
    parts = parse_http_url(url)
    normalized = normalize_youtube_video(url, parts)
    if normalized != url:
        url = normalized
        parts = urlsplit(url)
    suffix = Path(unquote(parts.path)).suffix.lower().lstrip(".")
    file_link = suffix in IMAGE_SUFFIX | AUDIO_SUFFIX | VIDEO_SUFFIX
    for domain, (name, instructions) in SOCIAL_DOWNLOADS.items():
        if domain_is(parts.hostname.rstrip("."), (domain,)):
            if file_link:
                try:
                    direct = direct_info(url)
                except requests.RequestException:
                    direct = None
                if direct:
                    return direct
            return inspect_social_post(url, parts, name, instructions)
    public_url(url)
    if parts.hostname == "open.spotify.com":
        return inspect_spotify(parts)
    if parts.hostname == COMMONS_DOMAIN and unquote(parts.path).startswith("/wiki/Category:"):
        return inspect_commons(parts, progress or (lambda *_: None))
    if domain_is(parts.hostname, (YANDEX_STREAM_DOMAIN,)):
        return inspect_yandex_stream(url, parts)
    if MUSIC_HOST.fullmatch(parts.hostname):
        return inspect_yandex_music(url, parts)
    if album := album_source(parts):
        if album[0] == "Flickr":
            return inspect_flickr(album[1], progress)
        return inspect_album(*album)
    if playlist_id := vk_playlist_id(parts):
        return inspect_vk_playlist(url, playlist_id)
    vk_url = normalize_vk_video(url, parts)
    if vk_url != url:
        url = vk_url
        parts = urlsplit(url)
        suffix = Path(unquote(parts.path)).suffix.lower().lstrip(".")
        file_link = suffix in IMAGE_SUFFIX | AUDIO_SUFFIX | VIDEO_SUFFIX
    known_platform = domain_is(parts.hostname, PLATFORMS)
    vimeo = parts.hostname == "vimeo.com" or parts.hostname.endswith(".vimeo.com")
    vimeo_file_link = vimeo_download_link(url)
    if vimeo and not vimeo_file_link:
        return inspect_vimeo(url, parts)
    if not known_platform or file_link or vimeo_file_link:
        try:
            direct = direct_info(url)
        except requests.RequestException:
            direct = None
        if direct:
            if vimeo_file_link and suffix in VIDEO_SUFFIX:
                direct["title"] = Path(unquote(parts.path)).stem
            return direct
    if vimeo_file_link:
        raise MediaError("Vimeo did not provide the file. " + VIMEO_HELP)
    try:
        with PublicDownloader(ydl_options()) as ydl:
            info = ydl.extract_info(url, download=False, process=False)
            if info.get("_type") in {"playlist", "multi_video"}:
                raise MediaError("Paste a single video or file URL.")
            if info.get("is_live") or info.get("live_status") in {"is_live", "is_upcoming"}:
                raise MediaError("Wait until the recording has ended.")
            # A transparent URL may resolve to a single media item on another site.
            info = ydl.process_ie_result(info, download=False)
    except DownloadError as exc:
        raise extractor_error(exc) from exc
    if info.get("_type") in {"playlist", "multi_video"} or info.get("entries"):
        raise MediaError("Paste a single video or file URL.")
    if info.get("is_live"):
        raise MediaError("Wait until the recording has ended.")
    if info.get("has_drm") is True or info.get("availability") in {"private", "premium_only", "subscriber_only", "needs_auth"}:
        raise MediaError("This media is protected or requires access. Use a public link.")
    duration = info.get("duration")
    playable = [f for f in reversed(info.get("formats") or []) if not f.get("has_drm")
                and f.get("url", "").startswith(("http://", "https://")) and f.get("ext") != "mhtml"
                and (has_stream(f, "v") or has_stream(f, "a"))]
    videos = [f for f in playable if has_stream(f, "v")]
    audios = [f for f in playable if has_stream(f, "a") and not has_stream(f, "v")]
    muxed = [f for f in videos if has_stream(f, "a")]
    groups = {}
    selections = {}

    def add(mode, tracks, strip=False):
        first = tracks[0]
        ext = ("mkv" if len(tracks) > 1 or strip and mode == "silent" else
               "mka" if strip else first["ext"])
        if mode == "audio":
            label = "Audio track"
            codec = first.get("acodec")
        else:
            height, width, fps = first.get("height"), first.get("width"), first.get("fps")
            label = f"{width} × {height}" if width and height else first.get("resolution") or "Video"
            if fps:
                label += f" · {fps:g} fps"
            codec = first.get("vcodec")
        if codec and codec != "unknown":
            label += " · " + codec.split(".")[0]
        sizes = [estimate_size(track, duration) for track in tracks]
        amount = sum(size for size, _ in sizes) if all(size for size, _ in sizes) and not strip else None
        key = str(len(selections))
        audio_track = next((track for track in tracks if has_stream(track, "a")), None) if mode != "silent" else None
        audio_rate = audio_track.get("abr") if audio_track else None
        if audio_track and not has_stream(audio_track, "v"):
            audio_rate = audio_rate or audio_track.get("tbr")
        video_rate = first.get("vbr") if mode != "audio" else None
        if mode != "audio" and not has_stream(first, "a"):
            video_rate = video_rate or first.get("tbr")
        groups.setdefault(mode, []).append({"key": key, "label": label, "ext": ext, "size": amount,
                                           "estimate": any(approx for _, approx in sizes) or len(tracks) > 1,
                                           "height": first.get("height"), "audio_kbps": audio_rate, "video_kbps": video_rate,
                                           "total_kbps": first.get("tbr") if mode == "video" and len(tracks) == 1 else None})
        selections[key] = {"mode": mode, "ids": [f["format_id"] for f in tracks], "ext": ext, "strip": strip}

    silent_keys = {(f.get("width"), f.get("height"), f.get("fps"), f.get("vcodec")) for f in videos
                   if not has_stream(f, "a")}
    for video in videos:
        attached = has_stream(video, "a")
        if attached or audios:
            add("video", [video] if attached else [video, audios[0]])
        fingerprint = (video.get("width"), video.get("height"), video.get("fps"), video.get("vcodec"))
        if not attached or fingerprint not in silent_keys:
            add("silent", [video], strip=attached)
    for audio in audios or muxed[:1]:
        add("audio", [audio], strip=has_stream(audio, "v"))
    thumbs = [t for t in info.get("thumbnails") or [] if t.get("url", "").startswith(("https://", "http://"))
              and not urlsplit(t["url"]).path.lower().endswith((".mhtml", ".vtt"))]
    if info.get("thumbnail") and not thumbs:
        thumbs = [{"url": info["thumbnail"]}]
    seen = set()
    for thumb in reversed(thumbs):
        if thumb["url"] in seen:
            continue
        seen.add(thumb["url"])
        width, height = thumb.get("width"), thumb.get("height")
        label = f"Thumbnail · {width} × {height}" if width and height else "Thumbnail"
        key = str(len(selections))
        groups.setdefault("image", []).append({"key": key, "label": label, "ext": None, "size": None, "estimate": False})
        selections[key] = {"mode": "image", "thumb": thumb["url"]}
    if not playable:
        raise MediaError("The platform did not return playable tracks for this link.")
    result = {"title": info.get("title") or parts.hostname, "source": info.get("extractor_key") or parts.hostname,
              "duration": duration, "formats": groups, "_choices": selections, "_url": url}
    video_id = info.get("id")
    if (info.get("extractor_key") == "Youtube" and isinstance(video_id, str) and re.fullmatch(YOUTUBE_VIDEO_ID, video_id)
            and url == f"https://www.youtube.com/watch?v={video_id}"):
        result["embed_video"] = video_id
    else:
        for kind, candidates, extensions in (("video", muxed or videos, {"mp4", "webm"}),
                                             ("audio", audios, {"m4a", "mp3", "opus", "ogg", "wav", "flac"})):
            track = next((fmt for fmt in candidates if fmt.get("protocol") in {"http", "https"} and fmt["ext"] in extensions), None)
            if track:
                result["_playback"] = {"url": track["url"], "ext": track["ext"], "kind": kind}
                break
    return result


def fetch_direct(url, dest, progress, limit=MAX_BYTES, session=None, *, throttle=None, throttle_progress=None):
    partial_file = dest.with_name(dest.name + ".part")
    deadline = time.monotonic() + 1800
    attempts = 1 if throttle else 2
    try:
        with (nullcontext(session) if session else requests.Session()) as client:
            for attempt in range(attempts):
                try:
                    with open_url(client, "GET", url, throttle=throttle, progress=throttle_progress,
                                  headers={"Accept-Encoding": "identity"}) as response:
                        check_download_access(response)
                        response.raise_for_status()
                        write_response(response, partial_file, progress, limit, deadline)
                    partial_file.replace(dest)
                    return
                except requests.RequestException as exc:
                    if isinstance(exc, requests.HTTPError) and exc.response is not None:
                        retry = exc.response.status_code in TRANSIENT_HTTP and not exc.response.headers.get("Retry-After")
                    else:
                        retry = isinstance(exc, (requests.Timeout, requests.ConnectionError,
                                                 requests.exceptions.ChunkedEncodingError))
                    if not retry or attempt + 1 == attempts or time.monotonic() >= deadline:
                        raise MediaError("The server did not provide a complete file. Check the link and try again.") from exc
                    progress(None, "Transfer interrupted. Retrying once")
    finally:
        partial_file.unlink(missing_ok=True)


def write_response(response, destination, progress, limit, deadline):
    if response.status_code != 200:
        raise MediaError("The source did not return the full file.")
    header = response.headers.get("Content-Length", "")
    encoding = response.headers.get("Content-Encoding", "identity").lower()
    length = int(header) if re.fullmatch(r"[0-9]{1,14}", header) and encoding == "identity" else None
    if length is not None and length > limit:
        raise MediaError("The source file exceeds the download size limit.")
    count = 0
    with destination.open("wb") as stream:
        for chunk in response.iter_content(256 * 1024):
            if time.monotonic() >= deadline:
                raise MediaError("The download exceeded its time limit.")
            count += len(chunk)
            if count > limit:
                raise MediaError("The source file exceeds the download size limit.")
            stream.write(chunk)
            progress(100 * count / length if length else None, "Downloading file")
    if not count or (length is not None and count != length):
        raise requests.exceptions.ChunkedEncodingError("Incomplete download")


def copy_streams(source, mode, directory, progress, meta):
    if mode not in meta["modes"]:
        raise MediaError("This file has no tracks for the selected media type.")
    if mode == "silent" and meta.get("audio_index") is not None:
        index, ext = meta["video_index"], "mkv"
    elif mode == "audio" and meta["kind"] == "video":
        index, ext = meta["audio_index"], "mka"
    else:
        return source
    dest = directory / f"streams.{ext}"
    run_ffmpeg(source, ["-map", f"0:{index}", "-c", "copy"], dest, meta["duration"], progress, "Extracting track")
    return dest


def download(info, mode, key, directory, progress, limit=MAX_BYTES):
    social_context = info.get("_social_context")
    if mode == "album":
        return download_album(info["_photos"], directory, progress, flickr=info["source"] == "Flickr",
                              credits=info.get("_credits"), social_context=social_context)
    if mode == "playlist":
        return download_playlist(info["_playlist"], directory, progress, max_height=int(key))
    published = info.get("_published_files", {}).get(key)
    direct = published or info.get("_direct") or info.get("_vimeo_files", {}).get(key) or info.get("_social_files", {}).get(key)
    selected = info.get("_choices", {}).get(key)

    def transfer(value, label):
        progress(value * 0.96 if value is not None else None, label)

    def remux(value, label):
        progress(96 + value * 0.04, label)

    if direct:
        path = directory / ("source." + direct["ext"])
        social = key in info.get("_social_files", {})
        known_size = direct.get("size") or (info.get("size") if info.get("_direct") else None)
        if published:
            limit = min(limit, published["size"])
        if known_size and known_size > limit:
            raise MediaError("The source file exceeds the download size limit.")
        if published and published["publication"]["label"] == "Wikimedia Commons":
            with commons_session() as session:
                fetch_direct(direct["url"], path, transfer, limit=limit, session=session, throttle=commons_throttle,
                             throttle_progress=lambda label: progress(None, label))
        elif social:
            with social_session(social_context) as session:
                fetch_direct(direct["url"], path, transfer, limit=limit, session=session)
        elif (known_size is not None and known_size < MIN_PARALLEL_BYTES
              or not try_aria2(direct["url"], path, limit, transfer, open_url)):
            fetch_direct(direct["url"], path, transfer, limit=limit)
        meta = inspect_file(path)
        if published:
            verify_recording(path, meta, published)
        if social and meta["kind"] == "image":
            actual = {"jpeg": "jpg", "mpo": "jpg"}.get(meta["format"].lower(), meta["format"].lower())
            if actual not in IMAGE_SUFFIX:
                raise MediaError("The source returned an unsupported image format.")
            if actual != direct["ext"]:
                path = path.rename(directory / ("source." + actual))
        if meta["kind"] == "image" and path.suffix[1:] not in IMAGE_SUFFIX:
            raise MediaError("The source returned a different file type.")
        return copy_streams(path, mode, directory, remux, meta)
    if "thumb" in selected:
        path = directory / "cover"
        fetch_direct(selected["thumb"], path, progress, limit=limit)
        meta = inspect_file(path)
        if meta["kind"] != "image":
            raise MediaError("The source did not provide a thumbnail.")
        ext = {"jpeg": "jpg", "tiff": "tiff"}.get(meta["format"].lower(), meta["format"].lower())
        if ext not in IMAGE_SUFFIX:
            raise MediaError("This thumbnail format is unsupported.")
        return path.rename(directory / ("cover." + ext))
    require_tools()
    ids = selected["ids"]

    def selector(context):
        by_id = {fmt["format_id"]: fmt for fmt in context["formats"] if not fmt.get("has_drm")}
        if not all(item in by_id for item in ids):
            return
        tracks = [by_id[item] for item in ids]
        if len(tracks) == 1:
            yield tracks[0]
        else:
            yield {"format_id": "+".join(ids), "ext": "mkv", "requested_formats": tracks,
                   "protocol": "+".join(f["protocol"] for f in tracks)}

    def hook(event):
        if event.get("downloaded_bytes", 0) > limit:
            raise MediaError("The source exceeds the remaining 2 GiB limit.")
        total = event.get("total_bytes") or event.get("total_bytes_estimate")
        index = 0
        fmt = event.get("info_dict", {}).get("format_id")
        if fmt in ids:
            index = ids.index(fmt)
        if event["status"] == "downloading":
            fraction = min(1, event.get("downloaded_bytes", 0) / total) if total else None
            progress((index + fraction) / len(ids) * 96 if fraction is not None else None, "Downloading tracks")
        elif event["status"] == "finished":
            progress((index + 1) / len(ids) * 96, "Preparing downloaded tracks")

    try:
        with PublicDownloader({**ydl_options(), "max_filesize": limit, "format": selector, "outtmpl": str(directory / "source.%(ext)s"),
                               "merge_output_format": "mkv", "progress_hooks": [hook]}) as ydl:
            ydl.extract_info(info["_url"], download=True)
    except DownloadError as exc:
        raise extractor_error(exc) from exc
    paths = [p for p in directory.glob("source.*") if p.is_file() and len(p.suffixes) == 1]
    if len(paths) != 1:
        raise MediaError("The source did not return a complete file or exceeded the download limit.")
    path = paths[0]
    if path.stat().st_size > limit:
        raise MediaError("The source exceeds the remaining 2 GiB limit.")
    return copy_streams(path, mode, directory, remux, inspect_file(path))


def download_album(photos, directory, progress, flickr=False, credits=None, social_context=None):
    archive_path = directory / "album.zip"
    scratch = directory / "image"
    remaining = MAX_BYTES
    file_credits = []
    with (commons_session() if credits else social_session(social_context)) as session, ZipFile(archive_path, "w") as archive:
        throttle = flickr_throttle if flickr else commons_throttle if credits else None
        for index, candidates in enumerate(photos, 1):
            label = f"Downloading photo {index} of {len(photos)}"
            percent = (index - 1) * 100 / len(photos)
            progress(percent, label)
            try:
                for position, url in enumerate(candidates, 1):
                    try:
                        fetch_direct(url, scratch, lambda *_: None, limit=remaining, session=session,
                                     throttle=throttle, throttle_progress=lambda note: progress(percent, note))
                        break
                    except MediaError as exc:
                        cause = exc.__cause__
                        status = (cause.response.status_code if isinstance(cause, requests.HTTPError)
                                  and cause.response is not None else None)
                        if position == len(candidates) or status not in {404, 410, 500, 502, 503, 504}:
                            raise
                with Image.open(scratch) as image:
                    ext = {"JPEG": "jpg", "TIFF": "tiff", "MPO": "jpg"}.get(image.format, image.format.lower())
                    if ext not in IMAGE_SUFFIX:
                        raise MediaError("The source returned an unsupported format.")
                    image.verify()
            except (UnidentifiedImageError, Image.DecompressionBombError, OSError, MediaError) as exc:
                raise MediaError(f"Could not add photo {index} of {len(photos)}. {exc}") from exc
            remaining -= scratch.stat().st_size
            filename = f"{index:04}.{ext}"
            archive.write(scratch, arcname=filename)
            if credits:
                file_credits.append({**credits[index - 1], "file": filename})
            scratch.unlink()
        if file_credits:
            archive.writestr("credits.json", json.dumps(file_credits, ensure_ascii=False, indent=2))
    return archive_path


def download_playlist(videos, directory, progress, max_height=0):
    require_tools()
    archive_path = directory / "playlist.zip"
    remaining = MAX_BYTES
    count = len(videos)
    with ZipFile(archive_path, "w") as archive:
        for index, url in enumerate(videos, 1):
            progress((index - 1) * 100 / count, f"Checking video {index} of {count}")
            try:
                info = inspect_link(url)
                choices = info["formats"].get("video") or info["formats"].get("silent") or []
                if max_height:
                    choices = [item for item in choices if item.get("height") and item["height"] <= max_height]
                if not choices:
                    raise MediaError("The source did not provide a video track at the selected resolution.")
                if remaining <= 0:
                    raise MediaError("The playlist exceeds the 2 GiB total limit.")
                mode = "video" if info["formats"].get("video") else "silent"

                def report(value, label):
                    fraction = (value or 0) / 100
                    progress((index - 1 + fraction) * 100 / count, f"Video {index} of {count} · {label}")

                with TemporaryDirectory(dir=directory) as work:
                    source = download(info, mode, choices[0]["key"], Path(work), report, limit=remaining)
                    size = source.stat().st_size
                    if size > remaining:
                        raise MediaError("The playlist exceeds the 2 GiB total limit.")
                    title = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", info["title"])[:95].strip(" .") or "Video"
                    archive.write(source, arcname=f"{index:02} {title}{source.suffix}")
                    remaining -= size
            except MediaError as exc:
                raise MediaError(f"Could not save video {index} of {count}. {exc}") from exc
    return archive_path


def download_yandex_collection(info, tracks, output, directory, progress):
    archive_path = directory / "music.zip"
    remaining = MAX_BYTES
    collection_cover = cover_art(info.get("_collection_cover"), public_document)
    report, failures = [], []
    saved = 0
    with ZipFile(archive_path, "w") as archive:
        for index, track in enumerate(tracks, 1):
            def update(value, label):
                progress((index - 1 + (value or 0) / 100) * 100 / len(tracks),
                         f"Track {index} of {len(tracks)} · {label}")

            try:
                update(0, "Checking the public track page")
                source_info = inspect_yandex_music(track["url"], urlsplit(track["url"]))
                tags = source_info.get("_music_tags", {})
                if not source_info["formats"].get("audio") and source_info.get("can_find_recording"):
                    source_info = find_recordings(source_info, open_url, direct_info, update,
                                                  commons_session=commons_session, commons_throttle=commons_throttle)
                choices = source_info["formats"].get("audio", [])
                publications = source_info.get("_published_files")
                if publications is not None:
                    choices = [choice for choice in choices
                               if publications.get(choice["key"], {}).get("match") == "exact"]
                if not choices:
                    raise MediaError("No downloadable copy of this recording was found.")
                key = choices[0]["key"]
                if remaining <= 0:
                    raise MediaError("The archive exceeds the 2 GiB limit.")
                with TemporaryDirectory(dir=directory) as work:
                    path = download(source_info, "audio", key, Path(work),
                                    lambda value, label: update((value or 0) * 0.65, label), limit=remaining)
                    lyrics, embedded_cover = source_payload(path)
                    if output != "original" and path.suffix != f".{output}":
                        dest = Path(work) / f"converted.{output}"
                        meta = inspect_file(path)

                        def encoding(value, label):
                            update(65 + (value or 0) * 0.32, label)

                        if output == "flac" and meta["audio_codec"] == "flac":
                            run_ffmpeg(path, ["-map", f'0:{meta["audio_index"]}', "-c:a", "copy"], dest,
                                       meta["duration"], encoding, "Extracting FLAC")
                        else:
                            convert(path, dest, "audio", options({"format": output}, "audio"), encoding, meta)
                        path = dest
                    cover = ((jpeg_cover(embedded_cover) if embedded_cover else None)
                             or (collection_cover if info["music_collection"]["type"] == "album" else None)
                             or cover_art(tags.get("cover"), public_document))
                    update(98, "Writing tags")
                    tag_audio(path, tags, cover, lyrics)
                    stem = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", track["title"])[:95].strip(" .") or "Track"
                    stem = f"{track['position']:03} {stem}"
                    lyrics_bytes = lyrics.encode("utf-8")
                    size = path.stat().st_size + len(lyrics_bytes)
                    if size > remaining:
                        raise MediaError("The archive exceeds the 2 GiB limit.")
                    archive.write(path, arcname=f"{stem}{path.suffix}")
                    if lyrics:
                        archive.writestr(f"{stem}{'.lrc' if timed_lines(lyrics) else '.txt'}", lyrics_bytes)
                    remaining -= size
            except (MediaError, requests.RequestException) as exc:
                reason = str(exc) if isinstance(exc, MediaError) else "The audio server could not be reached."
                failures.append(f"{track['position']:03} {track['title']} — {reason}")
                continue
            saved += 1
            publication = (publications or {}).get(key, {}).get("publication")
            if publication:
                report.append(f"{stem}{path.suffix} — {publication['title']} / {publication['artist']}\n"
                              f"{publication['license']} · {publication['license_url']}\n{publication['page']}")
            else:
                report.append(f"{stem}{path.suffix} — {track['url']}")
        if not saved:
            raise MediaError(f"None of the selected tracks could be saved. {failures[0]}")
        archive.writestr("tracks.txt", "\n\n".join(report + (["Skipped tracks", *failures] if failures else [])) + "\n")
        if collection_cover and len(collection_cover) <= remaining:
            archive.writestr("cover.jpg", collection_cover)
    if archive_path.stat().st_size > MAX_BYTES:
        raise MediaError("The archive exceeds the 2 GiB limit.")
    return archive_path, saved
