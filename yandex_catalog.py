"""Parse track metadata and explicit download links from the public Yandex Music catalog."""

import json
import re
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit

MUSIC_DOMAINS = tuple(f"music.yandex.{suffix}" for suffix in ("ru", "com", "by", "kz", "uz", "ua", "kg", "am", "az"))
MUSIC_HOST = re.compile("|".join(map(re.escape, MUSIC_DOMAINS)))
TRACK_PATH = re.compile(r"/album/([0-9]+)/track/([0-9]+)/?")
SHORT_TRACK_PATH = re.compile(r"/track/([0-9]+)/?")
ALBUM_PATH = re.compile(r"/album/([0-9]+)/?")
PLAYLIST_PATH = re.compile(r"/playlists/[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}/?")
USER_PLAYLIST_PATH = re.compile(r"/users/[^/?#]+/playlists/[0-9]+/?")


def yandex_track_id(path):
    match = TRACK_PATH.fullmatch(path) or SHORT_TRACK_PATH.fullmatch(path)
    return match.groups()[-1] if match else None


def collection_type(path):
    if ALBUM_PATH.fullmatch(path):
        return "album"
    if PLAYLIST_PATH.fullmatch(path) or USER_PLAYLIST_PATH.fullmatch(path):
        return "playlist"
    return None


def field(data, name):
    value = data.get(name)
    return value.strip()[:500] if isinstance(value, str) else ""


class YandexCatalogPage(HTMLParser):
    def __init__(self, text, url):
        super().__init__()
        self.url = url
        self.title = ""
        self.downloads = []
        self.tracks = {}
        self.track_rows = []
        self.artist = ""
        self.duration = None
        self.cover = ""
        self.recording = {}
        self.album = {}
        self.playlist = {}
        self.recording_script = False
        self.in_heading = False
        self.in_version = False
        self.version = []
        self.track_card_depth = 0
        self.card_track = None
        self.feed(text)

    def handle_starttag(self, tag, attrs):
        data = dict(attrs)
        if tag == "script":
            self.recording_script = data.get("type") == "application/ld+json"
        elif tag == "h1":
            self.in_heading = True
        elif tag == "div":
            if self.track_card_depth or any(part.startswith("Meta_root__") for part in (data.get("class") or "").split()):
                self.track_card_depth += 1
        elif tag == "span" and self.in_heading:
            self.in_version = self.in_version or any(part.startswith("PageHeaderTitle_version__")
                                                        for part in (data.get("class") or "").split())
        elif tag == "meta":
            if data.get("property") == "og:title":
                self.title = data.get("content") or self.title
            elif data.get("property") == "og:image":
                self.cover = data.get("content") or self.cover
            elif data.get("property") == "og:description":
                parts = (data.get("content") or "").split(" • ")
                if len(parts) >= 2 and parts[1] in {"Трек", "Track"}:
                    self.artist = parts[0]
        elif tag == "a" and data.get("href"):
            url = urljoin(self.url, data["href"])
            target = urlsplit(url)
            if "download" in data and target.scheme == "https":
                self.downloads.append(url)
            track = yandex_track_id(target.path)
            label = (data.get("aria-label") or "").strip()
            if (track and target.scheme == "https" and target.hostname == urlsplit(self.url).hostname
                    and label.startswith(("Трек ", "Track "))):
                self.tracks.setdefault(track, {"title": label.split(maxsplit=1)[1],
                                               "url": f"https://{target.hostname}{target.path}"})
                if self.track_card_depth:
                    if self.card_track is None:
                        self.track_rows.append(track)
                    self.card_track = track
            elif (self.card_track and target.hostname == urlsplit(self.url).hostname
                  and re.fullmatch(r"/artist/\d+/?", target.path) and label.startswith(("Артист ", "Artist "))):
                entry = self.tracks[self.card_track]
                names = entry.get("artist", "").split(", ")
                artist = label.split(maxsplit=1)[1]
                if artist not in names:
                    entry["artist"] = ", ".join(filter(None, (*names, artist)))

    def handle_endtag(self, tag):
        if tag == "script":
            self.recording_script = False
        elif tag == "h1":
            self.in_heading = self.in_version = False
        elif tag == "span" and self.in_version:
            self.in_version = False
        elif tag == "div" and self.track_card_depth:
            self.track_card_depth -= 1
            if not self.track_card_depth:
                self.card_track = None

    def handle_data(self, text):
        if self.recording_script:
            self.read_structured_data(text)
        elif self.in_version:
            self.version.append(text)

    def read_structured_data(self, text):
        try:
            data = json.loads(text)
        except ValueError:
            return
        if not isinstance(data, dict) or not field(data, "url"):
            return
        try:
            target, current = urlsplit(urljoin(self.url, field(data, "url"))), urlsplit(self.url)
        except ValueError:
            return
        if target.hostname != current.hostname:
            return
        kind = data.get("@type")
        album = ALBUM_PATH.fullmatch(target.path)
        if kind == "MusicAlbum" and album and (target.path.rstrip("/") == current.path.rstrip("/")
                or current.path.startswith(f"/album/{album[1]}/track/")):
            self.album = data
        if kind == "MusicPlaylist" and target.path.rstrip("/") == current.path.rstrip("/"):
            self.playlist = data
        if (kind != "MusicRecording" or not (track_id := yandex_track_id(target.path))
                or track_id != yandex_track_id(current.path)):
            return
        self.recording = data
        artist = data.get("byArtist")
        if isinstance(artist, dict) and isinstance(artist.get("name"), str):
            self.artist = artist["name"].strip() or self.artist
        duration = re.fullmatch(r"PT(?:(\d{1,3})H)?(?:(\d{1,3})M)?(?:(\d{1,3})S)?", str(data.get("duration")))
        if duration:
            self.duration = sum(int(value or 0) * unit for value, unit in zip(duration.groups(), (3600, 60, 1))) or None

    @property
    def full_title(self):
        version = " ".join("".join(self.version).split())
        title = self.title.strip() or field(self.recording, "name")
        if title and version and not title.casefold().rstrip(")").endswith(version.casefold()):
            return f"{title} ({version})"
        return title

    def collection_tracks(self, kind):
        if kind == "playlist":
            return [self.tracks[track] for track in self.track_rows] if self.playlist else []
        rows = self.album.get("tracks")
        if not isinstance(rows, list) or not rows:
            album_path = urlsplit(self.url).path.rstrip("/")
            return [row for row in self.tracks.values() if urlsplit(row["url"]).path.startswith(f"{album_path}/track/")]
        tracks = []
        album_path = urlsplit(self.url).path.rstrip("/")
        for row in rows:
            if not isinstance(row, dict):
                continue
            try:
                url = urlsplit(urljoin(self.url, field(row, "url")))
            except ValueError:
                continue
            track = yandex_track_id(url.path)
            title = field(row, "name")
            if (track and title and url.hostname == urlsplit(self.url).hostname
                    and url.path.startswith(f"{album_path}/track/")):
                tracks.append({**self.tracks.get(track, {}), "title": title,
                               "url": f"https://{url.hostname}{url.path}"})
        return tracks

    def tags(self):
        tags = {"title": self.full_title, "artist": self.artist, "album": field(self.album, "name"),
                "genre": field(self.recording, "genre") or field(self.album, "genre"),
                "date": field(self.album, "datePublished"),
                "cover": self.cover or field(self.recording, "thumbnailUrl")}
        rows = self.album.get("tracks")
        if isinstance(rows, list):
            current = urlsplit(self.url).path.rstrip("/")
            for number, row in enumerate(rows, 1):
                if isinstance(row, dict) and field(row, "url").rstrip("/").endswith(current):
                    tags["tracknumber"] = f"{number}/{len(rows)}"
                    break
        return {key: val for key, val in tags.items() if val}
