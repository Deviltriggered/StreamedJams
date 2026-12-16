"""Read Spotify metadata through its public oEmbed or authorized Web API."""

import re
from functools import lru_cache
from html.parser import HTMLParser
from urllib.parse import urlsplit

import requests
import spotipy
from spotipy.cache_handler import MemoryCacheHandler
from spotipy.exceptions import SpotifyOauthError
from spotipy.oauth2 import SpotifyClientCredentials

from converter import MediaError
from streamedjams_config import APP_NAME, setting

TRACK_PATH = re.compile(r"/(?:intl-[a-z]{2,3}/)?track/([A-Za-z0-9]{22})/?")


class SpotifyTrackPage(HTMLParser):
    def __init__(self):
        super().__init__()
        self.details = {}
        self.artists = []

    def handle_starttag(self, tag, attrs):
        if tag != "meta":
            return
        data = dict(attrs)
        name = data.get("property") or data.get("name")
        content = (data.get("content") or "").strip()
        if name == "music:musician_description" and content:
            self.artists.append(content)
        elif name in {"og:title", "og:url", "og:type", "og:image", "music:duration"} and content:
            self.details.setdefault(name, content)


def public_track(url):
    try:
        with requests.get(url, timeout=(6, 10), allow_redirects=False, stream=True) as response:
            if response.status_code != 200:
                return None
            data = bytearray()
            for block in response.iter_content(chunk_size=32 * 1024):
                data.extend(block)
                if len(data) > 1024 ** 2:
                    return None
    except requests.RequestException:
        return None
    page = SpotifyTrackPage()
    page.feed(data.decode("utf-8", errors="replace"))
    details = page.details
    if details.get("og:url") != url or details.get("og:type") != "music.song" or not details.get("og:title"):
        return None
    duration = details.get("music:duration", "")
    seconds = int(duration) if re.fullmatch(r"[0-9]{1,6}", duration) else None
    return details["og:title"], ", ".join(dict.fromkeys(page.artists)), details.get("og:image"), seconds


def spotify_client():
    client_id = setting("SPOTIFY_CLIENT_ID")
    client_secret = setting("SPOTIFY_CLIENT_SECRET")
    if not client_id or not client_secret:
        return None
    return spotipy.Spotify(auth_manager=spotify_auth(client_id, client_secret),
                          requests_timeout=8, retries=0, status_retries=0)


@lru_cache(maxsize=1)
def spotify_auth(client_id, client_secret):
    return SpotifyClientCredentials(client_id=client_id, client_secret=client_secret,
                                    cache_handler=MemoryCacheHandler(), requests_timeout=8)


def web_api_track(track_id):
    try:
        if not (client := spotify_client()):
            return None
        track = client.track(track_id)
    except (spotipy.SpotifyException, SpotifyOauthError, requests.RequestException):
        return None
    if not track or not track.get("name"):
        return None
    images = track.get("album", {}).get("images") or []
    artists = ", ".join(artist["name"] for artist in track.get("artists", []) if artist.get("name"))
    duration_ms = track.get("duration_ms")
    return (track["name"], artists, images[0].get("url") if images else None,
            duration_ms / 1000 if isinstance(duration_ms, int) else None)


def search_spotify(query):
    result = {"source": "Spotify", "results": []}
    try:
        client = spotify_client()
        if not client:
            result["search_note"] = f"Set Spotify Web API credentials on this computer, then restart {APP_NAME}."
            return result
        payload = client.search(q=query, type="track", limit=8)
    except (spotipy.SpotifyException, SpotifyOauthError, requests.RequestException) as exc:
        status = getattr(exc, "http_status", None)
        messages = {401: "Spotify rejected these app credentials. Check them in the Developer Dashboard.",
                    403: "Spotify did not authorize this app for catalog search. Check its Web API access.",
                    429: "Spotify is rate limiting searches. Wait and try again."}
        if status == 403 and "premium subscription required" in str(exc).casefold():
            result["search_note"] = "Spotify requires an active Premium subscription for the owner of this developer app."
        else:
            result["search_note"] = messages.get(status, "Spotify search is unavailable. Try again in a moment.")
        return result
    for item in payload.get("tracks", {}).get("items", []) or []:
        track_id = item.get("id", "")
        if not re.fullmatch(r"[A-Za-z0-9]{22}", track_id) or not item.get("name"):
            continue
        result["results"].append({"title": item["name"], "url": f"https://open.spotify.com/track/{track_id}",
                                  "artist": ", ".join(artist["name"] for artist in item.get("artists", []) if artist.get("name"))})
    return result


def inspect_spotify(parts):
    match = TRACK_PATH.fullmatch(parts.path)
    if not match:
        raise MediaError("Use the open.spotify.com link for a single Spotify track.")
    url = f"https://open.spotify.com/track/{match[1]}"
    metadata = public_track(url) or web_api_track(match[1])
    if not metadata:
        try:
            with requests.get("https://open.spotify.com/oembed", params={"url": url},
                              timeout=(6, 10), allow_redirects=False) as response:
                if response.status_code == 200:
                    data = response.json()
                    if isinstance(data, dict) and data.get("title"):
                        metadata = data["title"], data.get("author_name") or "", data.get("thumbnail_url"), None
        except (requests.RequestException, ValueError):
            pass
    title, artist, artwork, duration = metadata or ("Spotify track", "", None, None)
    can_find = bool(metadata and artist and duration)
    instructions = ("Track details from Spotify. You can look for a separately published copy with an open license."
                    if can_find else "Paste a download link published by the rights holder to save this recording.")
    guide = {"url": url, "instructions": instructions}
    result = {"title": title, "artist": artist, "source": "Spotify", "formats": {}, "guide": guide}
    if can_find:
        result.update(duration=duration, can_find_recording=True)
    if isinstance(artwork, str):
        image = urlsplit(artwork)
        host = image.hostname or ""
        if image.scheme == "https" and (host == "i.scdn.co" or host.endswith(".spotifycdn.com")):
            result["_poster"] = artwork
    return result
