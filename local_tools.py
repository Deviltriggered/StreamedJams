"""Read metadata and derive previews for files already uploaded locally."""

import json
import shutil
import subprocess
from xml.etree.ElementTree import ParseError

import mutagen
from PIL import Image, ImageOps
from pymediainfo import MediaInfo

from converter import MediaError

AUDIO_FIELDS = {"title": "Title", "artist": "Artist", "album": "Album", "date": "Date", "genre": "Genre"}
CAMERA_FIELDS = {"Make": "Camera maker", "Model": "Camera model", "ISO": "ISO", "FNumber": "Aperture"}


def describe_file(path, meta):
    details = {}
    if "audio" in meta["modes"]:
        try:
            audio = mutagen.File(path, easy=True)
            if audio and audio.tags:
                for key, label in AUDIO_FIELDS.items():
                    if values := audio.tags.get(key):
                        details[label] = ", ".join(map(str, values))[:600]
        except (OSError, mutagen.MutagenError):
            pass
    try:
        if MediaInfo.can_parse():
            tracks = MediaInfo.parse(path, full=False, parse_speed=0.3)
            for group, label in ((tracks.video_tracks, "Video codec"), (tracks.audio_tracks, "Audio codec"),
                                  (tracks.image_tracks, "Image codec")):
                formats = list(dict.fromkeys(track.format for track in group if track.format))
                if formats:
                    details[label] = ", ".join(formats[:8])
            if tracks.audio_tracks:
                stream = tracks.audio_tracks[0]
                if stream.sampling_rate:
                    details["Sample rate"] = f"{stream.sampling_rate} Hz"
                if stream.channel_s:
                    details["Audio channels"] = str(stream.channel_s)
    except (OSError, RuntimeError, ValueError, ParseError):
        pass
    if meta["kind"] == "image" and (tool := shutil.which("exiftool")):
        try:
            raw = subprocess.check_output([tool, "-j", *(f"-{name}" for name in CAMERA_FIELDS), str(path)],
                                          stderr=subprocess.DEVNULL, timeout=10)
            camera = json.loads(raw)[0]
            details.update((label, str(camera[name])[:200]) for name, label in CAMERA_FIELDS.items() if name in camera)
        except (OSError, subprocess.SubprocessError, ValueError, IndexError):
            pass
    return details


def write_image_preview(path, target, image_format):
    if image_format in {"JPEG", "PNG", "WEBP"}:
        try:
            import pyvips
        except (ImportError, OSError):
            pass
        else:
            try:
                pyvips.Image.thumbnail(str(path), 640, height=420, size="down").webpsave(str(target), Q=82, strip=True)
                return
            except pyvips.Error:
                pass
    with Image.open(path) as image:
        thumb = ImageOps.exif_transpose(image)
        thumb.thumbnail((640, 420))
        if thumb.mode not in {"RGB", "RGBA"}:
            thumb = thumb.convert("RGBA" if "transparency" in thumb.info else "RGB")
        thumb.save(target, "WEBP", quality=82)


def fingerprint_audio(path):
    tool = shutil.which("fpcalc")
    if not tool:
        raise MediaError("Install Chromaprint's fpcalc executable to calculate a fingerprint.")
    try:
        process = subprocess.run([tool, "-json", "-length", "120", str(path)], capture_output=True, timeout=40)
        report = json.loads(process.stdout)
        if isinstance(report, dict) and isinstance(report.get("fingerprint"), str) and report["fingerprint"]:
            return {"fingerprint": report["fingerprint"]}
    except (OSError, subprocess.SubprocessError, ValueError):
        pass
    raise MediaError("Chromaprint could not calculate an audio fingerprint for this file.")
