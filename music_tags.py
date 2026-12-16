"""Read and write metadata on downloadable music files."""

import re
from io import BytesIO
from urllib.parse import urlsplit

from mutagen import MutagenError
from mutagen.flac import FLAC, Picture
from mutagen.id3 import APIC, SYLT, USLT, Frames
from mutagen.mp3 import MP3
from mutagen.mp4 import MP4, MP4Cover
from PIL import Image
from requests import RequestException

from converter import MediaError

FORMATS = {".mp3": MP3, ".m4a": MP4, ".flac": FLAC}
ID3_FIELDS = {"title": "TIT2", "artist": "TPE1", "album": "TALB", "genre": "TCON",
              "date": "TDRC", "tracknumber": "TRCK"}
MP4_FIELDS = {"title": "©nam", "artist": "©ART", "album": "©alb", "genre": "©gen", "date": "©day"}
COVER_HOST = "music-avatars.music.yandex.net"
TIMESTAMP = re.compile(r"\[(\d{1,4}):(\d{2})(?:[.:](\d{1,3}))?\]")


def jpeg_cover(raw):
    try:
        with Image.open(BytesIO(raw)) as image:
            if image.width * image.height > 16_000_000:
                return None
            image.thumbnail((1000, 1000))
            buffer = BytesIO()
            image.convert("RGB").save(buffer, format="JPEG", quality=90)
            return buffer.getvalue()
    except (ValueError, OSError, Image.DecompressionBombError):
        return None


def cover_art(url, fetch):
    if not url:
        return None
    try:
        target = urlsplit(url)
        if (target.scheme != "https" or target.netloc != COVER_HOST
                or not target.path.startswith("/get-music-")):
            return None
        final, raw = fetch(url)
        if urlsplit(final).netloc == COVER_HOST:
            return jpeg_cover(raw)
    except (MediaError, RequestException, ValueError):
        pass
    return None


def source_payload(path):
    """Read lyrics and front cover before a conversion strips the original tags."""
    reader = FORMATS.get(path.suffix.lower())
    if reader is None:
        return "", None
    try:
        audio = reader(path)
    except MutagenError:
        return "", None
    tags = audio.tags if audio.tags is not None else {}
    if reader is MP3 and audio.tags is not None:
        sync = next((frame for frame in tags.getall("SYLT") if frame.format == 2 and frame.text), None)
        if sync:
            lyrics = "\n".join(f"[{ms // 60000:02}:{ms % 60000 / 1000:06.3f}]{line}" for line, ms in sync.text)
        else:
            lyrics = next((frame.text for frame in tags.getall("USLT") if frame.text), "")
        pictures = tags.getall("APIC")
    elif reader is MP4:
        lyrics = next(iter(tags.get("©lyr", [])), "")
        return lyrics, next(iter(tags.get("covr", [])), None)
    else:
        lyrics = next((tags[key][0] for key in ("syncedlyrics", "lyrics", "unsyncedlyrics") if tags.get(key)), "")
        pictures = audio.pictures if reader is FLAC else []
    cover = next((picture.data for picture in pictures if picture.type == 3), None)
    return lyrics, cover


def timed_lines(lyrics):
    lines = []
    for line in lyrics.splitlines():
        prefix = re.match(r"(?:\[\d{1,4}:\d{2}(?:[.:]\d{1,3})?\])+", line)
        if prefix:
            for minutes, seconds, fraction in TIMESTAMP.findall(prefix[0]):
                ms = (int(minutes) * 60 + int(seconds)) * 1000 + int(fraction.ljust(3, "0"))
                lines.append((line[prefix.end():], ms))
    return sorted(lines, key=lambda entry: entry[1])


def tag_audio(path, metadata, cover=None, lyrics=""):
    reader = FORMATS.get(path.suffix.lower())
    if reader is None:
        return
    try:
        audio = reader(path)
        if audio.tags is None:
            audio.add_tags()
        tags = audio.tags
        if reader is MP3:
            for key, frame in ID3_FIELDS.items():
                if metadata.get(key):
                    tags.setall(frame, [Frames[frame](encoding=3, text=[metadata[key]])])
            if cover and not any(picture.type == 3 for picture in tags.getall("APIC")):
                tags.add(APIC(encoding=3, mime="image/jpeg", type=3, desc="Front cover", data=cover))
            if lyrics and not tags.getall("USLT"):
                tags.add(USLT(encoding=3, lang="und", desc="", text=lyrics))
            if lyrics and not tags.getall("SYLT") and (lines := timed_lines(lyrics)):
                tags.add(SYLT(encoding=3, lang="und", format=2, type=1, desc="", text=lines))
        elif reader is MP4:
            for key, atom in MP4_FIELDS.items():
                if metadata.get(key):
                    tags[atom] = [metadata[key]]
            if track := metadata.get("tracknumber"):
                tags["trkn"] = [tuple(map(int, track.split("/")))]
            if cover and not tags.get("covr"):
                tags["covr"] = [MP4Cover(cover, imageformat=MP4Cover.FORMAT_JPEG)]
            if lyrics and not tags.get("©lyr"):
                tags["©lyr"] = [lyrics]
        else:
            for key in ID3_FIELDS:
                if metadata.get(key):
                    tags[key] = [metadata[key]]
            if cover and not any(picture.type == 3 for picture in audio.pictures):
                picture = Picture()
                picture.type, picture.mime, picture.data = 3, "image/jpeg", cover
                audio.add_picture(picture)
            if lyrics and not tags.get("lyrics"):
                tags["lyrics"] = [lyrics]
        audio.save()
    except (MutagenError, ValueError) as exc:
        raise MediaError("Could not write the music tags to this audio file.") from exc
