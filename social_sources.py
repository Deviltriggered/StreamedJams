"""Read public social posts without logging in or retrying access denials."""

import json
import re
from html.parser import HTMLParser
from urllib.parse import urlsplit

import requests
from instaloader import Instaloader, InstaloaderException, Post
from instaloader.structures import get_json_structure

INSTAGRAM_PATH = re.compile(r"/(?:p|reels?|tv)/([A-Za-z0-9_-]{1,11})/?")
TIKTOK_PATH = re.compile(r"/@[^/]+/(?:video|photo)/([0-9]+)/?")
INSTAGRAM_CDN = ("cdninstagram.com", "fbcdn.net")
TIKTOK_CDN = ("tiktok.com", "tiktokcdn.com", "tiktokcdn-us.com", "tiktokcdn-eu.com", "tiktokv.com")


def social_session(context):
    session = requests.Session()
    if context:
        session.cookies.update(context["cookies"])
        session.headers["Referer"] = context["referer"]
    return session


def social_asset(url, kind, domains):
    if not isinstance(url, str):
        return None
    target = urlsplit(url)
    host = target.hostname or ""
    if target.scheme == "https" and target.username is None and any(
        host == domain or host.endswith("." + domain) for domain in domains
    ):
        ext = "mp4" if kind == "video" else "jpg"
        return {"url": url, "kind": kind, "ext": ext}


def download_permission(*groups):
    keys = ("canDownload", "can_download", "isDownloadable", "is_downloadable", "allowDownload", "allow_download")
    flags = [group[key] for group in groups if isinstance(group, dict) for key in keys if key in group]
    if any(flag is False or type(flag) is int and flag == 0 for flag in flags):
        return False
    if any(flag is True or type(flag) is int and flag == 1 for flag in flags):
        return True
    return None


def instagram_post(parts):
    match = INSTAGRAM_PATH.fullmatch(parts.path)
    if not match or parts.hostname not in {"instagram.com", "www.instagram.com", "m.instagram.com"}:
        return None
    loader = Instaloader(quiet=True, sleep=False, max_connection_attempts=1, request_timeout=8, iphone_support=False)
    try:
        post = Post.from_shortcode(loader.context, match[1])
        node = get_json_structure(post)["node"]
        if (node.get("user") or {}).get("is_private") or node.get("is_gated"):
            return None
        title = (post.caption or f"Instagram post by {post.owner_username}").splitlines()[0][:160]
        assets = []
        for item in node.get("carousel_media") or [node]:
            permission = download_permission(node, node.get("clips_metadata"), item, item.get("clips_metadata"))
            if permission is False:
                continue
            if item.get("is_video") or item.get("media_type") == 2:
                if permission is True:
                    versions = item.get("video_versions") or []
                    src = item.get("video_url") or (versions[0].get("url") if versions else None)
                    assets.append(social_asset(src, "video", INSTAGRAM_CDN))
            else:
                sizes = (item.get("image_versions2") or {}).get("candidates") or []
                src = item.get("display_url") or (sizes[0].get("url") if sizes else None)
                assets.append(social_asset(src, "image", INSTAGRAM_CDN))
        return title, [asset for asset in assets if asset]
    except (InstaloaderException, requests.RequestException, KeyError, ValueError):
        return None
    finally:
        loader.context.close()


class TikTokPage(HTMLParser):
    def __init__(self):
        super().__init__()
        self.active = False
        self.payload = {}

    def handle_starttag(self, tag, attrs):
        if tag == "script":
            self.active = dict(attrs).get("id") in {"__UNIVERSAL_DATA_FOR_REHYDRATION__", "SIGI_STATE"}

    def handle_data(self, data):
        if self.active:
            try:
                value = json.loads(data)
            except ValueError:
                return
            if isinstance(value, dict):
                self.payload.update(value)

    def handle_endtag(self, tag):
        if tag == "script":
            self.active = False


def tiktok_post(final_url, body):
    parts = urlsplit(final_url)
    match = TIKTOK_PATH.fullmatch(parts.path)
    if not match or parts.hostname not in {"www.tiktok.com", "tiktok.com", "m.tiktok.com"}:
        return None
    page = TikTokPage()
    page.feed(body.decode("utf-8", errors="replace"))
    detail = page.payload.get("__DEFAULT_SCOPE__", {}).get("webapp.video-detail", {})
    if type(detail.get("statusCode")) is int and detail["statusCode"] != 0:
        return None
    item = detail.get("itemInfo", {}).get("itemStruct") or page.payload.get("ItemModule", {}).get(match[1])
    if not item or str(item.get("id")) != match[1] or item.get("privateItem"):
        return None
    video = item.get("video") or {}
    control = item.get("itemControl") or {}
    permission = download_permission(item, video, control)
    title = (item.get("desc") or "TikTok post").strip()[:160] or "TikTok post"
    assets = []
    if permission is not False and not (item.get("downloadForbidden") or control.get("downloadForbidden")):
        # downloadAddr is the URL provided for saving. Never substitute the playback URL.
        assets.append(social_asset(video.get("downloadAddr"), "video", TIKTOK_CDN))
        for photo in (item.get("imagePost") or {}).get("images", []):
            src = photo.get("downloadUrl")
            if not src and permission is True:
                urls = (photo.get("imageURL") or {}).get("urlList") or []
                src = urls[0] if urls else None
            assets.append(social_asset(src, "image", TIKTOK_CDN))
    return title, [asset for asset in assets if asset]
