"""Find independently published audio with matching metadata and a file-level download."""

import hashlib
import json
import math
import re
import time
import unicodedata
from base64 import b32decode
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
from html import unescape
from pathlib import PurePosixPath
from urllib.parse import parse_qs, quote, unquote, urlsplit

import requests

from converter import MediaError
from http_limits import DownloadThrottle, check_download_access

ARCHIVE = "https://archive.org"
INCOMPETECH = "https://incompetech.com/music/royalty-free/"
OPENVERSE = "https://api.openverse.org/v1/audio/"
CCMIXTER = "https://ccmixter.org/api/query"
COMMONS = "https://commons.wikimedia.org/w/api.php"
MAX_RECORDING_BYTES = 256 * 1024 ** 2
MAX_METADATA_BYTES = 2 * 1024 ** 2
MAX_MATCHES = 8
ITEM_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,99}")
AUDIO_FORMATS = {"flac": 2, "wav": 2, "mp3": 1, "m4a": 1, "ogg": 1, "opus": 1}
PUBLIC_DOMAIN_MARK = "Public Domain Mark 1.0"
SOURCE_PRIORITY = {"Incompetech": 3, "Wikimedia Commons": 2, "ccMixter": 2, "Internet Archive": 1}
archive_throttle = DownloadThrottle("Internet Archive")
openverse_throttle = DownloadThrottle("Openverse")
ccmixter_throttle = DownloadThrottle("ccMixter")
VERSION_WORDS = re.compile(r"\b(?:acoustic|demo|edit|faster|instrumental|live|mix|remaster(?:ed)?|remix|slower|version)\b", re.I)
VERSION_SUFFIX = re.compile(r"^(.*?)\s*(?:\(([^()]*)\)|\[([^\[\]]*)\]|\s+[–—-]\s+(.+)|\s+(faster|slower)(?:\s+version)?)$", re.I)


def normalized(value):
    text = unicodedata.normalize("NFKC", value).casefold()
    return " ".join(re.findall(r"[^\W_]+", text))


def strings(value):
    return [x for x in (value if isinstance(value, list) else [value]) if isinstance(x, str) and x.strip()]


def version_parts(title):
    match = VERSION_SUFFIX.fullmatch(title)
    if match:
        version = next((part.strip() for part in match.groups()[1:] if part), "")
        if VERSION_WORDS.search(version):
            return match[1].strip(), re.sub(r"\s+version$", "", normalized(version))
    return title, ""


def clean_title(title, artist):
    title = re.sub(r"\s*\(ISRC [A-Z]{2}[A-Z0-9]{3}[0-9]{7}\)\s*$", "", title, flags=re.I)
    title = re.sub(r"^" + re.escape(artist) + r"\s*[-–—~:]\s*", "", title, flags=re.I)
    return re.sub(r"\s+by\s+" + re.escape(artist) + r"$", "", title, flags=re.I).strip()


def credited(value, artist):
    return normalized(artist) in {normalized(name.split(", ", 1)[0]) for name in strings(value)}


def title_match(candidate, title):
    base, version = version_parts(candidate)
    wanted_base, wanted_version = version_parts(title)
    if normalized(base) != normalized(wanted_base):
        return None
    return "exact" if version == wanted_version else "alternate"


def matched_duration(candidate, title, seconds, duration):
    match = title_match(candidate, title)
    if seconds is None or match is None:
        return None
    if match == "exact" and abs(seconds - duration) > 3:
        return None
    if match == "alternate" and seconds < min(duration, max(20, duration * 0.4)):
        return None
    return match


def matching_title(metadata, title, artist):
    if credited(metadata.get("creator"), artist):
        return next((name for value in strings(metadata.get("title"))
                     if title_match(name := clean_title(value, artist), title)), None)
    return None


def duration_seconds(value):
    try:
        seconds = 0.0
        for part in str(value).split(":"):
            seconds = seconds * 60 + float(part)
    except (ValueError, OverflowError):
        return None
    return seconds if math.isfinite(seconds) and seconds > 0 else None


def open_license(value):
    for candidate in strings(value):
        try:
            address = urlsplit(candidate.strip())
        except ValueError:
            continue
        if address.scheme not in {"http", "https"} or address.netloc not in {"creativecommons.org", "www.creativecommons.org"}:
            continue
        if match := re.fullmatch(r"/licenses/(by|by-sa)/(\d\.\d)/?", address.path):
            return f"CC {match[1].upper()} {match[2]}", f"https://creativecommons.org/licenses/{match[1]}/{match[2]}/"
        if address.path.rstrip("/").lower() == "/publicdomain/zero/1.0":
            return "CC0 1.0", "https://creativecommons.org/publicdomain/zero/1.0/"
        if address.path.rstrip("/").lower() == "/publicdomain/mark/1.0":
            return PUBLIC_DOMAIN_MARK, "https://creativecommons.org/publicdomain/mark/1.0/"
    return None


def restricted(*values):
    return any(value is True or type(value) is int and value == 1
               or any(item.lower().strip() in {"true", "1", "yes"} for item in strings(value)) for value in values)


def published_file(url, page, label, title, artist, license_info, size, seconds, match, sha1=None, bitrate=None):
    extension = PurePosixPath(urlsplit(url).path).suffix.lower().lstrip(".")
    ext = {"oga": "ogg", "wave": "wav"}.get(extension, extension)
    size = str(size)
    if (ext not in AUDIO_FORMATS or not re.fullmatch(r"[0-9]{1,10}", size) or not 0 < int(size) <= MAX_RECORDING_BYTES
            or not match or not license_info):
        return None
    checksum = sha1.lower() if isinstance(sha1, str) and re.fullmatch(r"[a-fA-F0-9]{40}", sha1) else None
    return {"kind": "audio", "ext": ext, "size": int(size), "duration": seconds, "sha1": checksum,
            "bitrate": bitrate, "url": url, "match": match,
            "publication": {"label": label, "page": page, "title": title, "artist": artist, "match": match,
                            "license": license_info[0], "license_url": license_info[1]}}


def published_json(session, url, open_url, **options):
    with open_url(session, "GET", url, **options) as response:
        check_download_access(response)
        response.raise_for_status()
        final = urlsplit(response.url)
        if final.scheme != "https" or final.hostname != urlsplit(url).hostname:
            raise MediaError("The publisher redirected the metadata request away from its catalog.")
        data = bytearray()
        deadline = time.monotonic() + 20
        for chunk in response.iter_content(32 * 1024):
            data.extend(chunk)
            if time.monotonic() > deadline:
                raise MediaError("The publisher took too long to send the recording metadata.")
            if len(data) > MAX_METADATA_BYTES:
                raise MediaError("The publisher returned too much metadata for one recording.")
    return json.loads(data)


def archive_json(session, endpoint, open_url, progress, params=None):
    value = published_json(session, ARCHIVE + endpoint, open_url, params=params, throttle=archive_throttle,
                           progress=lambda title: progress(None, title))
    return value if isinstance(value, dict) else {}


@lru_cache(maxsize=1)
def incompetech_catalog(open_url, _hour):
    with requests.Session() as session:
        catalog = published_json(session, INCOMPETECH + "pieces.json", open_url)
    return catalog if isinstance(catalog, list) else []


def incompetech_recording(title, artist, duration, open_url, direct_info):
    if normalized(artist) != "kevin macleod":
        return []
    results = []
    for piece in incompetech_catalog(open_url, int(time.monotonic()) // 3600):
        if not isinstance(piece, dict) or not isinstance(candidate := piece.get("title"), str):
            continue
        seconds = duration_seconds(piece.get("length"))
        match = matched_duration(candidate, title, seconds, duration)
        isrc = str(piece.get("isrc", ""))
        name = str(piece.get("filename", ""))
        if (not match or not re.fullmatch(r"USUAN[0-9]{7}", isrc)
                or not re.fullmatch(r"[^/\\\x00-\x1f]+\.mp3", name, re.I)):
            continue
        direct = direct_info(INCOMPETECH + "mp3-royaltyfree/" + quote(name, safe=""))
        if not direct or direct["_direct"]["ext"] != "mp3" or not 0 < (direct.get("size") or 0) <= MAX_RECORDING_BYTES:
            continue
        file_url = urlsplit(direct["_direct"]["url"])
        if file_url.scheme != "https" or file_url.hostname not in {"incompetech.com", "www.incompetech.com"}:
            continue
        item = published_file(direct["_direct"]["url"], INCOMPETECH + "index.html?isrc=" + isrc, "Incompetech",
                              candidate, "Kevin MacLeod", ("CC BY 4.0", "https://creativecommons.org/licenses/by/4.0/"),
                              direct["size"], seconds, match)
        if item:
            results.append(item)
            if len(results) >= 4:
                break
    return results


def archive_recordings(report, item, title, artist, duration):
    metadata = report.get("metadata") or {}
    if (not isinstance(metadata, dict) or metadata.get("identifier") != item or metadata.get("mediatype") != "audio"
            or restricted(report.get("is_dark"), metadata.get("access-restricted-item"), metadata.get("private"))
            or not (candidate := matching_title(metadata, title, artist))):
        return []
    license_info = open_license(metadata.get("licenseurl"))
    if not license_info or license_info[0] == PUBLIC_DOMAIN_MARK:
        return []
    options = []
    for file in report.get("files") or []:
        if not isinstance(file, dict) or not isinstance(name := file.get("name"), str):
            continue
        path = PurePosixPath(name)
        seconds = duration_seconds(file.get("length"))
        match = matched_duration(candidate, title, seconds, duration)
        if (not match or path.is_absolute() or ".." in path.parts or re.search(r"[\\\x00-\x1f]", name)
                or restricted(file.get("private"))):
            continue
        file_title = file.get("title") or path.stem
        if not isinstance(file_title, str) or title_match(clean_title(file_title, artist), candidate) != "exact":
            continue
        if file.get("licenseurl") and open_license(file["licenseurl"]) != license_info:
            continue
        sha1 = str(file.get("sha1", ""))
        asset = published_file(f"{ARCHIVE}/download/{item}/{quote(name, safe='/')}", f"{ARCHIVE}/details/{item}",
                               "Internet Archive", candidate, artist, license_info, file.get("size"), seconds, match,
                               sha1.lower() if re.fullmatch(r"[a-fA-F0-9]{40}", sha1) else None)
        if asset:
            options.append(asset)
    return options


def find_recordings(source, open_url, direct_info, progress, *, commons_session=None, commons_throttle=None):
    title = source["title"]
    artist = source["artist"].split(", ", 1)[0].strip()
    duration = source["duration"]
    if not all(0 < len(value) <= 200 and normalized(value) for value in (title, artist)):
        raise MediaError("The catalog did not provide a usable title and artist for matching.")

    unavailable = []
    progress(None, "Checking independently published recordings")
    try:
        options = incompetech_recording(title, artist, duration, open_url, direct_info)
    except (requests.RequestException, ValueError):
        options = []
        unavailable.append("Incompetech")
    author_titles = [item["publication"]["title"] for item in options]
    with ThreadPoolExecutor(max_workers=3) as executor:
        tasks = {"Internet Archive": executor.submit(find_archive_recordings, title, artist, duration, open_url, progress),
                 "ccMixter": executor.submit(find_ccmixter, title, artist, duration, open_url, progress)}
        if commons_session:
            tasks["Wikimedia Commons"] = executor.submit(find_commons_audio, title, artist, duration, open_url, progress,
                                                           commons_session, commons_throttle)
        for label, task in tasks.items():
            try:
                copies = task.result()[:MAX_MATCHES]
                options.extend(item for item in copies if not (
                    item["publication"]["license"] in {"CC0 1.0", PUBLIC_DOMAIN_MARK}
                    and any(title_match(item["publication"]["title"], work) == "exact" for work in author_titles)
                ))
            except (MediaError, requests.RequestException, ValueError):
                unavailable.append(label)
    if not options:
        return {**source, "can_find_recording": False, "guide": {**source["guide"], "instructions":
                "The catalogs that responded did not return a suitable recording with an open license."},
                "unavailable_catalogs": unavailable}

    unique = list({item["url"]: item for item in options}.values())
    unique.sort(key=lambda item: (item["match"] == "exact", item["publication"].get("downloadable", True), AUDIO_FORMATS[item["ext"]],
                                  SOURCE_PRIORITY[item["publication"]["label"]],
                                  item["bitrate"] or item["size"] * 8 / item["duration"]), reverse=True)
    exact = [item for item in unique if item["match"] == "exact"]
    alternate = [item for item in unique if item["match"] == "alternate"]
    first = exact[:MAX_MATCHES - min(3, len(alternate))]
    files = {str(key): item for key, item in enumerate(first + alternate[:MAX_MATCHES - len(first)])}
    formats = [{"key": key, "ext": item["ext"], "size": item["size"], "label": item["publication"]["label"],
                "duration": item["duration"], "audio_kbps": (item["bitrate"] or item["size"] * 8 / item["duration"]) / 1000,
                "bitrate_estimated": item["bitrate"] is None} for key, item in files.items()]
    return {"title": title, "artist": source["artist"], "source": "Licensed recordings", "duration": duration,
            "formats": {"audio": formats}, "_published_files": {key: item for key, item in files.items()
                                                              if item["publication"].get("downloadable", True)},
            "publications": {key: item["publication"] for key, item in files.items()}, "unavailable_catalogs": unavailable}


def find_archive_recordings(title, artist, duration, open_url, progress):
    def quoted(value):
        return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'

    base, _ = version_parts(title)
    query = f"mediatype:audio AND title:{quoted(base)} AND creator:{quoted(artist)}"
    options = []
    try:
        with requests.Session() as session:
            progress(None, "Searching Internet Archive for licensed copies")
            search = archive_json(session, "/advancedsearch.php", open_url, progress, {
                "q": query, "fl[]": ["identifier", "title", "creator", "licenseurl"], "rows": MAX_MATCHES, "output": "json",
            })
            seen = set()
            for doc in search.get("response", {}).get("docs", []):
                if not isinstance(doc, dict):
                    continue
                item = doc.get("identifier")
                if (not isinstance(item, str) or not ITEM_ID.fullmatch(item) or item in seen or not matching_title(doc, title, artist)
                        or not (license_info := open_license(doc.get("licenseurl"))) or license_info[0] == PUBLIC_DOMAIN_MARK):
                    continue
                seen.add(item)
                if len(seen) > 4:
                    break
                try:
                    report = archive_json(session, "/metadata/" + item, open_url, progress)
                except requests.HTTPError as exc:
                    if exc.response is not None and exc.response.status_code in {404, 410, 500, 502, 503, 504}:
                        continue
                    raise
                options.extend(archive_recordings(report, item, title, artist, duration))
    except (requests.RequestException, ValueError) as exc:
        if not options:
            raise MediaError("Internet Archive could not verify downloadable copies. Try again shortly.") from exc

    return options


def publication_url(url, host, prefix):
    if not isinstance(url, str):
        return False
    target = urlsplit(url)
    return target.scheme == "https" and target.netloc == host and target.path.startswith(prefix)


def commons_page_id(url):
    if not publication_url(url, "commons.wikimedia.org", "/"):
        return None
    target = urlsplit(url)
    match = re.fullmatch(r"/wiki/Special:Redirect/page/([1-9][0-9]{0,11})", unquote(target.path))
    if match:
        return match[1]
    if target.path == "/w/index.php":
        values = parse_qs(target.query).get("curid", [])
        if len(values) == 1 and re.fullmatch(r"[1-9][0-9]{0,11}", values[0]):
            return values[0]
    return None


def commons_audio_candidates(report, title, artist, duration):
    results = []
    for page in report.get("query", {}).get("pages", []):
        media = next(iter(page.get("videoinfo", [])), {})
        if not (url := media.get("url")) or not publication_url(url, "upload.wikimedia.org", "/wikipedia/commons/"):
            continue
        if media.get("width") != 0 or media.get("height") != 0:
            continue
        metadata = {k: v.get("value") for k, v in media.get("extmetadata", {}).items() if isinstance(v, dict)}
        author = unescape(re.sub(r"<[^>]*>", "", str(metadata.get("Artist") or ""))).strip()
        name = metadata.get("ObjectName") or PurePosixPath(unquote(urlsplit(url).path)).stem
        candidate = clean_title(unescape(re.sub(r"<[^>]*>", "", str(name))), artist)
        seconds = duration_seconds(media.get("duration"))
        match = matched_duration(candidate, title, seconds, duration)
        license_info = open_license(metadata.get("LicenseUrl"))
        page_url = media.get("descriptionurl")
        if (not credited(author, artist) or metadata.get("Restrictions") or not match or not license_info
                or license_info[0] == PUBLIC_DOMAIN_MARK and str(metadata.get("Copyrighted")).lower() != "false"
                or not publication_url(page_url, "commons.wikimedia.org", "/wiki/File:")):
            continue
        bitrate = next((field.get("value") for field in media.get("metadata", []) if field.get("name") == "bitrate"), None)
        asset = published_file(url, page_url, "Wikimedia Commons", candidate, author, license_info,
                               media.get("size"), seconds, match, media.get("sha1"), duration_seconds(bitrate))
        if asset:
            results.append(asset)
    return results


def find_commons_audio(title, artist, duration, open_url, progress, commons_session, commons_throttle):
    base, _ = version_parts(title)
    with requests.Session() as session:
        index = published_json(session, OPENVERSE, open_url,
                               params={"q": base, "source": "wikimedia_audio", "page_size": 12,
                                       "license": "by,by-sa,cc0,pdm"}, throttle=openverse_throttle,
                               progress=lambda label: progress(None, label))
    if not isinstance(index, dict) or not isinstance(index.get("results"), list):
        raise MediaError("Openverse did not return a list of recordings.")
    ids = {}
    for row in index.get("results", []):
        if not isinstance(row, dict) or row.get("source") != "wikimedia_audio" or not credited(row.get("creator"), artist):
            continue
        if page_id := commons_page_id(row.get("foreign_landing_url")):
            ids[page_id] = None
    if not ids:
        return []
    with commons_session() as session:
        report = published_json(session, COMMONS, open_url,
                                params={"action": "query", "format": "json", "formatversion": 2, "prop": "videoinfo",
                                        "pageids": "|".join(list(ids)[:8]), "viprop": "url|size|sha1|metadata|extmetadata",
                                        "viextmetadatafilter": "LicenseUrl|Artist|ObjectName|Restrictions|Copyrighted"},
                                throttle=commons_throttle, progress=lambda label: progress(None, label))
    if not isinstance(report, dict) or report.get("error"):
        raise MediaError("Wikimedia Commons could not verify the indexed recordings.")
    return commons_audio_candidates(report, title, artist, duration)


def find_ccmixter(title, artist, duration, open_url, progress):
    base, _ = version_parts(title)
    with requests.Session() as session:
        rows = published_json(session, CCMIXTER, open_url, params={"f": "json", "search": base, "search_type": "match", "limit": 12},
                              throttle=ccmixter_throttle, progress=lambda label: progress(None, label))
    if not isinstance(rows, list):
        raise MediaError("ccMixter did not return a list of recordings.")
    results = []
    for row in rows:
        if not isinstance(row, dict) or not credited([row.get("user_real_name"), row.get("user_name")], artist):
            continue
        candidate = clean_title(str(row.get("upload_name") or ""), artist)
        license_info = open_license(row.get("license_url"))
        page = row.get("file_page_url")
        if (not title_match(candidate, title) or not license_info or license_info[0] == PUBLIC_DOMAIN_MARK
                or not publication_url(page, "ccmixter.org", "/files/")):
            continue
        for file in row.get("files", []):
            url = file.get("download_url")
            data = file.get("file_format_info") or {}
            seconds = duration_seconds(data.get("ps"))
            match = matched_duration(candidate, title, seconds, duration)
            if (not match or data.get("media-type") != "audio" or restricted(file.get("file_is_remote"))
                    or file.get("file_order") not in (None, 0, "0")
                    or not publication_url(url, "ccmixter.org", "/content/")):
                continue
            encoded = (file.get("file_extra") or {}).get("sha1") or ""
            checksum = b32decode(encoded).hex() if re.fullmatch(r"[A-Z2-7]{32}", encoded) else None
            asset = published_file(url, page, "ccMixter", candidate, row.get("user_real_name") or artist, license_info,
                                   file.get("file_rawsize"), seconds, match, checksum)
            if asset:
                results.append(asset)
    with requests.Session() as session:
        for asset in results[:4]:
            try:
                with open_url(session, "GET", asset["url"], headers={"Range": "bytes=0-0", "Accept-Encoding": "identity"},
                              throttle=ccmixter_throttle, progress=lambda label: progress(None, label)) as response:
                    asset["publication"]["downloadable"] = response.status_code in {200, 206}
            except (MediaError, requests.RequestException):
                asset["publication"]["downloadable"] = False
    return results[:4]


def verify_recording(path, metadata, selected):
    if (metadata["kind"] != "audio" or abs(metadata["duration"] - selected["duration"]) > 3
            or metadata["size"] != selected["size"]):
        raise MediaError("The downloaded recording differs from the selected publication.")
    if selected["sha1"]:
        digest = hashlib.sha1(usedforsecurity=False)
        with path.open("rb") as audio:
            for chunk in iter(lambda: audio.read(256 * 1024), b""):
                digest.update(chunk)
        if digest.hexdigest() != selected["sha1"]:
            raise MediaError("The downloaded recording failed the publisher's checksum.")
