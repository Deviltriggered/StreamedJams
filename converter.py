"""Local media inspection and conversion."""

import json
import math
import os
import shutil
import subprocess
import time
from contextvars import ContextVar
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory, TemporaryFile

from PIL import Image, ImageOps, ImageSequence, UnidentifiedImageError

OUTPUTS = {
    "video": ("mp4", "mkv", "webm"),
    "silent": ("mp4", "mkv", "webm"),
    "audio": ("mp3", "m4a", "opus", "wav", "flac"),
    "image": ("jpg", "png", "webp"),
}
LOSSLESS_AUDIO = {"wav", "flac"}
QUALITIES = ("high", "standard", "small")
AUDIO_BITRATES = dict(high=224, standard=160, small=96)
MIB = 1024 ** 2
MAX_BYTES = 2 * 1024 * MIB
STICKER_LIMITS = {"telegram-video": 256000, "telegram-static": 512000}
show_console = ContextVar("show_console", default=False)
DEMUXERS = "mov,matroska,webm,avi,mpeg,mpegts,flv,asf,mp3,aac,wav,flac,ogg,aiff,ac3,m4v,rm,au"
PRESETS = {
    "webm-mp4": ("mp4", ("video", "silent"), "WebM → MP4 · Copy tracks", "Compatible WebM video and audio"),
    "mov-mp4": ("mp4", ("video", "silent"), "MOV / MKV → MP4 · Copy tracks", "MOV or MKV with MP4-compatible codecs"),
    "video-mkv": ("mkv", ("video", "silent"), "Video → MKV · Copy tracks", "MP4, MOV, AVI or WebM"),
    "video-webm": ("webm", ("video", "silent"), "MKV / MP4 → WebM · Copy tracks", "VP8, VP9 or AV1 with Opus or Vorbis audio"),
    "wav-flac": ("flac", ("audio",), "WAV → FLAC · Lossless", "16- or 24-bit PCM WAV"),
    "flac-wav": ("wav", ("audio",), "FLAC → WAV · Lossless", "FLAC with up to 24 bits per sample"),
    "aac-m4a": ("m4a", ("audio",), "AAC → M4A · Copy track", "Raw AAC audio"),
    "m4a-aac": ("aac", ("audio",), "M4A → AAC · Copy track", "AAC audio in M4A or MP4"),
    "webp-png": ("png", ("image",), "WebP → PNG · Lossless pixels", "Still or animated WebP"),
    "png-webp": ("webp", ("image",), "PNG → WebP · Lossless pixels", "Static PNG with up to 8 bits per channel"),
    "image-png": ("png", ("image",), "JPEG / BMP → PNG · Preserve pixels", "Static RGB, indexed or grayscale JPEG or BMP"),
    "telegram-video": ("webm", ("silent", "image"), "Telegram video sticker", "Video or animated image · VP9 with no audio"),
    "telegram-static": ("png", ("image",), "Telegram static sticker", "Static image · Transparent padding"),
}
VIDEO_COPY_INPUTS = {"webm-mp4": {"webm"}, "mov-mp4": {"mov", "matroska"}, "video-mkv": {"mov", "mp4", "avi", "webm"},
                     "video-webm": {"mp4", "matroska"}}
COPY_VIDEO_CODECS = {"mp4": {"h264", "hevc", "av1", "vp9", "mpeg4"}, "webm": {"av1", "vp8", "vp9"}}
COPY_AUDIO_CODECS = {"mp4": {"aac", "alac", "mp3", "opus", "ac3", "eac3"}, "webm": {"opus", "vorbis"}}


class MediaError(Exception):
    pass


def require_tools():
    for tool in ("ffmpeg", "ffprobe"):
        if not shutil.which(tool):
            raise MediaError(f"{tool} was not found. Install FFmpeg and add it to PATH.")


def inspect_file(path):
    try:
        with Image.open(path) as image:
            width, height = image.size
            if image.getexif().get(274) in {5, 6, 7, 8}:
                width, height = height, width
            animated = image.format in {"GIF", "PNG", "WEBP"} and getattr(image, "is_animated", False)
            duration = sum(frame_duration(frame) for frame in ImageSequence.Iterator(image)) / 1000 if animated else None
            png_depth = None
            if image.format == "PNG":
                with path.open("rb") as stream:
                    png_depth = stream.read(25)[24]
            return {"kind": "image", "modes": ["image"], "width": width, "height": height,
                    "format": image.format, "image_mode": image.mode, "png_depth": png_depth, "animated": animated,
                    "duration": duration, "size": path.stat().st_size}
    except UnidentifiedImageError:
        pass
    except (Image.DecompressionBombError, OSError) as exc:
        raise MediaError("The image could not be read or is too large.") from exc

    require_tools()
    result = subprocess.run(
        ["ffprobe", "-v", "error", "-protocol_whitelist", "file,pipe", "-format_whitelist", DEMUXERS,
         "-show_streams", "-show_format", "-of", "json", str(path)],
        capture_output=True, timeout=30,
    )
    if result.returncode:
        raise MediaError("The file is damaged or its format is unsupported.")
    data = json.loads(result.stdout)
    streams = data.get("streams", [])
    videos = [s for s in streams if s["codec_type"] == "video" and not s.get("disposition", {}).get("attached_pic")]
    audios = [s for s in streams if s["codec_type"] == "audio"]
    video, audio = next(iter(videos), None), next(iter(audios), None)
    if not video and not audio:
        raise MediaError("No video or audio tracks were found.")
    modes = (["video", "silent"] if video and audio else ["silent"] if video else [])
    if audio:
        modes.append("audio")
    try:
        duration = float(data["format"].get("duration") or 0)
    except ValueError:
        duration = 0
    width, height = (video.get("width"), video.get("height")) if video else (None, None)
    if video and any(int(item.get("rotation", 0)) % 180 for item in video.get("side_data_list", [])):
        width, height = height, width
    rate = str(data["format"].get("bit_rate", ""))
    container = data["format"]["format_name"].split(",")[0]
    if container == "matroska":
        with path.open("rb") as media:
            if b"\x42\x82\x84webm" in media.read(4096):
                container = "webm"
    elif container == "mov" and data["format"].get("tags", {}).get("major_brand", "").strip() != "qt":
        container = "mp4" if video else "m4a"
    return {"kind": "video" if video else "audio", "modes": modes, "width": width, "height": height,
            "total_kbps": int(rate) / 1000 if rate.isdecimal() else None,
            "duration": duration, "format": container,
            "size": path.stat().st_size, "video_index": video and video["index"],
            "video_codec": video and video.get("codec_name"),
            "frame_rate": video and video.get("avg_frame_rate"),
            "video_alpha": bool(video and video.get("tags", {}).get("alpha_mode") == "1"),
            "webm_alpha": any(s.get("tags", {}).get("alpha_mode") == "1" for s in videos),
            "video_codecs": [s.get("codec_name") for s in videos], "audio_codecs": [s.get("codec_name") for s in audios],
            "audio_index": audio and audio["index"], "audio_codec": audio and audio.get("codec_name"),
            "audio_bits": int(bits) if audio and (bits := str(audio.get("bits_per_raw_sample") or "")).isdecimal() else None,
            "sample_rate": audio and audio.get("sample_rate"), "channels": audio and audio.get("channels")}


def preset_mode(preset, meta):
    fmt = meta["format"]
    if preset in VIDEO_COPY_INPUTS:
        output = PRESETS[preset][0]
        if meta["kind"] != "video" or fmt not in VIDEO_COPY_INPUTS[preset]:
            return None
        if output in COPY_VIDEO_CODECS and not set(meta["video_codecs"]) <= COPY_VIDEO_CODECS[output]:
            return None
        if output == "mp4" and meta.get("webm_alpha"):
            return None
        if output in COPY_AUDIO_CODECS and not set(meta["audio_codecs"]) <= COPY_AUDIO_CODECS[output]:
            return None
        return "video" if "video" in meta["modes"] else "silent"
    if preset == "telegram-video":
        return "silent" if meta["kind"] == "video" else "image" if meta.get("animated") else None
    if meta["kind"] == "image":
        mode = meta["image_mode"]
        allowed = {
            "webp-png": fmt == "WEBP",
            "png-webp": fmt == "PNG" and meta["png_depth"] <= 8 and not meta.get("animated"),
            "image-png": fmt in {"JPEG", "BMP"} and mode in {"1", "L", "P", "RGB", "RGBA"},
            "telegram-static": not meta.get("animated"),
        }
        return "image" if allowed.get(preset) else None
    codec = meta["audio_codec"]
    allowed = {
        "wav-flac": fmt == "wav" and codec in {"pcm_s16le", "pcm_s24le"},
        "flac-wav": fmt == "flac" and codec == "flac" and (meta["audio_bits"] or 0) in range(4, 25),
        "aac-m4a": fmt == "aac" and codec == "aac",
        "m4a-aac": fmt == "m4a" and codec == "aac",
    }
    return "audio" if allowed.get(preset) else None


def clip_bounds(raw, duration=0):
    if not isinstance(raw, dict):
        raise MediaError("Enter the clip start and end in seconds.")
    start, end = raw.get("start"), raw.get("end")
    if (type(start) not in (int, float) or type(end) not in (int, float) or not 0 <= start < end <= 9e9
            or duration and (start >= duration or end > duration + 0.05)):
        raise MediaError("Choose a start and end within the video.")
    return start, min(end, duration) if duration else end


def options(raw, mode):
    if (preset := raw.get("preset")) is not None:
        if not isinstance(preset, str) or preset not in PRESETS or mode not in PRESETS[preset][1]:
            raise MediaError("Choose a preset for this media type.")
        result = {"preset": preset, "format": PRESETS[preset][0]}
        if raw.get("clip") is not None:
            raise MediaError("Use custom settings to trim video at exact times.")
        if preset == "telegram-video":
            start, end = raw.get("start", 0), raw.get("end")
            if (type(start) not in (int, float) or not math.isfinite(start) or start < 0
                    or end is not None and (type(end) not in (int, float) or not math.isfinite(end)
                                           or not 0 < end - start <= 3.000001)):
                raise MediaError("Choose a fragment of up to 3 seconds.")
            result.update(start=start, end=end)
        return result
    fmt = raw.get("format")
    if mode not in OUTPUTS or fmt not in OUTPUTS[mode]:
        raise MediaError("Choose an output format for this media type.")
    quality = raw.get("quality", "standard")
    if quality not in QUALITIES:
        raise MediaError("Choose a quality preset.")

    def number(name, lower, upper):
        value = raw.get(name)
        if value in (None, ""):
            return None
        try:
            value = float(value)
        except (ValueError, TypeError) as exc:
            raise MediaError("Enter a numeric size.") from exc
        if not math.isfinite(value) or not lower <= value <= upper:
            raise MediaError(f"Enter a value between {lower} and {upper}.")
        return value

    target = number("target", 0.01, 2048)
    if target and fmt in LOSSLESS_AUDIO:
        raise MediaError("Choose MP3, M4A, or Opus to set an audio size target.")
    dimension = number("dimension", 16, 8192) if mode != "audio" else None
    choices = {"fps": (24, 25, 30, 50, 60), "rate": (22050, 32000, 44100, 48000), "channels": (1, 2)}
    advanced = {key: raw.get(key) for key in choices}
    if any(value is not None and (type(value) is not int or value not in choices[key])
           for key, value in advanced.items()):
        raise MediaError("Check the frame rate, sample rate, and audio channels.")
    clip = raw.get("clip")
    if clip is not None and mode not in {"video", "silent"}:
        raise MediaError("Video trimming is available for video output.")
    if clip is not None:
        clip_bounds(clip)
    return {"format": fmt, "quality": quality, "target": int(target * MIB) if target else None, "clip": clip,
            "dimension": int(dimension) if dimension else None, **advanced}


def convert_image(source, dest, opts, progress):
    fmt = opts["format"]
    target = opts["target"]
    with Image.open(source) as original:
        image = ImageOps.exif_transpose(original).convert("RGBA")
        profile = original.info.get("icc_profile") if original.mode in {"RGB", "RGBA"} else None
    if opts["dimension"]:
        image.thumbnail((opts["dimension"],) * 2, Image.Resampling.LANCZOS)
    if fmt == "jpg":
        matte = Image.new("RGB", image.size, "white")
        matte.paste(image, mask=image.getchannel("A"))
        image = matte
    elif image.getchannel("A").getextrema() == (255, 255):
        image = image.convert("RGB")
    max_quality = dict(high=94, standard=85, small=67)[opts["quality"]]
    for attempt in range(12):
        progress(8 + attempt * 7, "Encoding image")

        def encode(quality):
            buffer = BytesIO()
            config = {"icc_profile": profile} if profile else {}
            if fmt == "png":
                config["optimize"] = True
            else:
                config["quality"] = quality
            image.save(buffer, "JPEG" if fmt == "jpg" else fmt.upper(), **config)
            return buffer.getvalue()

        best = encode(max_quality)
        if target is None or len(best) <= target:
            dest.write_bytes(best)
            return
        if fmt != "png":
            low, high = 25, max_quality - 1
            best_match = None
            while low <= high:
                mid = (low + high) // 2
                candidate = encode(mid)
                if len(candidate) <= target:
                    best_match = candidate
                    low = mid + 1
                else:
                    high = mid - 1
            if best_match is not None:
                dest.write_bytes(best_match)
                return
        factor = max(0.35, min(0.8, 0.95 * math.sqrt(target / len(best))))
        new_size = tuple(max(1, int(side * factor)) for side in image.size)
        if new_size == image.size:
            break
        image = image.resize(new_size, Image.Resampling.LANCZOS)
    raise MediaError("The image did not fit the size limit. Increase the target size.")


def run_ffmpeg(source, args, destination, duration, progress, label, *, input_args=(), demuxers=DEMUXERS):
    require_tools()
    command = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-y"]
    output = ["-protocol_whitelist", "file,pipe", "-format_whitelist", demuxers,
              *input_args, "-i", str(source), *args, str(destination)]

    def report(line):
        key, _, value = line.strip().partition("=")
        if key == "out_time_us" and duration and value.lstrip("-").isdigit():
            progress(max(0, min(99, int(int(value) / 10000 / duration))), label)

    if show_console.get() and os.name == "nt":
        with TemporaryDirectory() as folder:
            path = Path(folder) / "progress.txt"
            path.touch()
            with path.open(encoding="utf-8") as events, subprocess.Popen(
                command + ["-progress", str(path), "-stats", *output], creationflags=subprocess.CREATE_NEW_CONSOLE,
            ) as process:
                while process.poll() is None:
                    for line in events:
                        report(line)
                    time.sleep(0.2)
                for line in events:
                    report(line)
                if process.returncode:
                    raise MediaError("FFmpeg failed in the console. Turn off the console to show its error here.")
                return
    with TemporaryFile() as log:
        with subprocess.Popen(
            command + ["-progress", "pipe:1", "-nostats", *output],
            stdout=subprocess.PIPE, stderr=log, text=True, encoding="utf-8", errors="replace",
        ) as process:
            for line in process.stdout:
                report(line)
            if process.wait():
                log.seek(0)
                detail = log.read(1024).decode("utf-8", "replace").strip()
                raise MediaError(f"FFmpeg could not process the file. {detail}")


def webp_to_png(source, dest, progress):
    with Image.open(source) as image:
        if image.format != "WEBP":
            raise MediaError("Choose a WebP image for this preset.")
        metadata = {key: image.info[key] for key in ("icc_profile", "exif") if image.info.get(key)}
        progress(10, "Converting WebP to PNG")
        if not image.is_animated:
            image.save(dest, "PNG", **metadata)
            return
        if image.n_frames * image.width * image.height * 4 > 256 * MIB:
            raise MediaError("This animation is too large to export as PNG.")
        frames, durations = [], []
        for index in range(image.n_frames):
            image.seek(index)
            frames.append(image.convert("RGBA"))
            durations.append(image.info.get("duration", 0))
        frames[0].save(dest, "PNG", save_all=True, append_images=frames[1:], duration=durations,
                       loop=image.info.get("loop", 0), blend=0, disposal=0, **metadata)


def sticker_canvas(image, edge=512):
    art = ImageOps.contain(image.convert("RGBA"), (edge, edge), Image.Resampling.LANCZOS)
    canvas = Image.new("RGBA", (512, 512))
    canvas.paste(art, ((512 - art.width) // 2, (512 - art.height) // 2))
    return canvas


def static_sticker(source, dest, progress, fit=False):
    with Image.open(source) as image:
        if getattr(image, "is_animated", False):
            raise MediaError("Choose the Telegram video sticker preset for animation.")
        image = ImageOps.exif_transpose(image)
        for attempt, edge in enumerate((480, 432, 384, 336, 288, 240) if fit else (512,)):
            progress(10 + attempt * 12, "Encoding sticker PNG")
            sticker_canvas(image, edge).save(dest, "PNG", optimize=True)
            if dest.stat().st_size <= STICKER_LIMITS["telegram-static"]:
                return


def encode_sticker(source, dest, stream, duration, progress, *, variant=None, preview=False, **input_options):
    edge = 256 if preview else 512
    fps = 15 if variant == "fps" else 30
    count = max(1, math.floor(duration * fps + 0.0001))
    artwork = 384 if variant == "fps" else edge
    frames = ["-map", f"0:{stream}", "-vf",
              f"fps={fps},trim=end_frame={count},format=yuva420p,"
              f"scale={artwork}:{artwork}:force_original_aspect_ratio=decrease:force_divisible_by=2,"
              f"setsar=1,pad={edge}:{edge}:(ow-iw)/2:(oh-ih)/2:color=black@0",
              "-an", "-c:v", "libvpx-vp9", "-pix_fmt", "yuva420p", "-deadline", "good",
              "-cpu-used", "4", "-row-mt", "1", "-map_metadata", "-1", "-map_chapters", "-1"]
    if not variant:
        return run_ffmpeg(source, frames + ["-crf", "37" if preview else "26", "-b:v", "0"], dest,
                          duration, progress, "Encoding sticker preview" if preview else "Encoding sticker WebM", **input_options)
    limit = STICKER_LIMITS["telegram-video"]
    budget = int(limit * 8 * 0.87 / max(duration, 0.2) / 1000)
    for _ in range(4):
        args = frames + ["-b:v", f"{budget}k", "-passlogfile", str(dest.parent / "sticker-pass")]
        run_ffmpeg(source, args + ["-pass", "1", "-f", "null"], os.devnull, duration,
                   lambda pct, label: progress(pct * 0.35, label), "Analyzing sticker frames", **input_options)
        run_ffmpeg(source, args + ["-pass", "2"], dest, duration,
                   lambda pct, label: progress(35 + pct * 0.64, label), "Encoding sticker WebM", **input_options)
        size = dest.stat().st_size
        if 0 < size <= limit:
            return
        budget = max(24, int(budget * min(0.8, limit / size * 0.8))) if size else 24


def frame_duration(frame):
    frame.load()
    return max(1, frame.info.get("duration", 33))


def sticker_bounds(meta, opts):
    start, end = opts.get("start", 0), opts.get("end")
    length = meta.get("duration")
    end = min(start + 3, length) if end is None and length else (start + 3 if end is None else end)
    if end <= start or length and end > length + 0.000001:
        raise MediaError("Choose a fragment within the original media.")
    return start, end


def sticker_frame(path, meta, second):
    if meta["kind"] == "image":
        with Image.open(path) as image:
            elapsed = 0
            for frame in ImageSequence.Iterator(image):
                elapsed += frame_duration(frame)
                if elapsed > second * 1000:
                    output = BytesIO()
                    ImageOps.contain(frame.convert("RGBA"), (480, 320), Image.Resampling.LANCZOS).save(output, "PNG")
                    return output.getvalue()
    else:
        require_tools()
        result = subprocess.run(
            ["ffmpeg", "-v", "error", "-nostdin", "-protocol_whitelist", "file,pipe",
             "-format_whitelist", DEMUXERS, "-ss", str(second), "-i", str(path),
             "-map", f"0:{meta['video_index']}", "-an", "-frames:v", "1",
             "-vf", "scale=480:320:force_original_aspect_ratio=decrease",
             "-threads", "1", "-c:v", "png", "-f", "image2pipe", "pipe:1"],
            capture_output=True, timeout=12,
        )
        if result.returncode == 0 and result.stdout:
            return result.stdout
    raise MediaError("No preview frame is available at this time.")


def video_sticker(source, dest, meta, progress, opts, *, preview=False):
    start, end = sticker_bounds(meta, opts)
    variant = opts.get("variant")
    if meta["kind"] == "video":
        decoder = {"vp8": "libvpx", "vp9": "libvpx-vp9"}.get(meta["video_codec"]) if meta["video_alpha"] else None
        seek = ("-ss", str(start)) if start else ()
        encode_sticker(source, dest, meta["video_index"], end - start, progress, variant=variant, preview=preview,
                       input_args=seek + ("-t", str(end - start + 0.12)) + (("-c:v", decoder) if decoder else ()))
        return
    with TemporaryDirectory(dir=dest.parent) as folder, Image.open(source) as image:
        if not getattr(image, "is_animated", False):
            raise MediaError("Choose a video or an animated image.")
        elapsed, count = 0, 0
        max_frames = max(1, math.floor((end - start) * 30 + 0.0001))
        for original in ImageSequence.Iterator(image):
            elapsed += frame_duration(original)
            boundary = min(max_frames, math.ceil((elapsed / 1000 - start) * 30 - 0.000001))
            if boundary > count:
                frame = sticker_canvas(original)
                for number in range(count, boundary):
                    frame.save(Path(folder) / f"frame-{number:03}.png", compress_level=1)
                count = boundary
            if count == max_frames:
                break
        if not count:
            raise MediaError("The fragment contains no animation frames.")
        encode_sticker(Path(folder) / "frame-%03d.png", dest, 0, count / 30, progress, variant=variant, preview=preview,
                       input_args=("-framerate", "30"), demuxers="image2")


def convert(source, dest, mode, opts, progress, meta=None):
    meta = meta or inspect_file(source)
    if mode not in meta["modes"]:
        raise MediaError("The input has no tracks for the selected media type.")
    preset = opts.get("preset")
    if preset:
        supported = preset_mode(preset, meta)
        if supported != mode and not (supported == "video" and mode == "silent" and preset in VIDEO_COPY_INPUTS):
            raise MediaError("This preset is unavailable for the source format or codecs.")
    if preset == "telegram-video":
        return video_sticker(source, dest, meta, progress, opts)
    if preset == "telegram-static":
        return static_sticker(source, dest, progress, bool(opts.get("variant")))
    if preset == "webp-png":
        return webp_to_png(source, dest, progress)
    if preset in VIDEO_COPY_INPUTS:
        tracks = ["-map", "0:V"] + (["-map", "0:a"] if mode == "video" else [])
        muxer = ["-movflags", "+faststart"] if opts["format"] == "mp4" else []
        return run_ffmpeg(source, tracks + ["-c", "copy"] + muxer, dest, meta["duration"], progress, "Copying tracks")
    if preset in {"wav-flac", "flac-wav", "aac-m4a", "m4a-aac"}:
        codec = {"wav-flac": "flac", "flac-wav": "pcm_s24le" if (meta["audio_bits"] or 0) > 16 else "pcm_s16le"}.get(preset, "copy")
        muxer = ["-movflags", "+faststart"] if preset == "aac-m4a" else []
        return run_ffmpeg(source, ["-map", f"0:{meta['audio_index']}", "-c:a", codec] + muxer, dest,
                          meta["duration"], progress, "Converting audio without quality loss")
    if preset in {"png-webp", "image-png"}:
        with Image.open(source) as original:
            image = ImageOps.exif_transpose(original)
            metadata = {key: image.info[key] for key in ("icc_profile", "exif") if image.info.get(key)}
            progress(10, "Encoding image")
            if preset == "png-webp":
                image.convert("RGBA" if "A" in image.getbands() or "transparency" in image.info else "RGB").save(
                    dest, "WEBP", lossless=True, exact=True, **metadata
                )
            else:
                image.save(dest, "PNG", **metadata)
        return
    if mode == "image":
        return convert_image(source, dest, opts, progress)
    fmt, target, quality = (opts[key] for key in ("format", "target", "quality"))
    duration = meta["duration"]
    seek, cut = (), []
    if clip := opts.get("clip"):
        start, end = clip_bounds(clip, duration)
        duration = end - start
        seek = ("-ss", str(start))
        cut = ["-t", str(duration)]
    if target and duration <= 0:
        raise MediaError("Duration is unknown. Use a quality preset or a different file.")
    video = mode != "audio"
    audio = mode != "silent"
    frame_args = []
    sound_args = []
    if video:
        width, height = meta["width"], meta["height"]
        factor = min(1, opts["dimension"] / min(width, height)) if opts["dimension"] and width and height else 1
        dims = f"{max(2, int(width * factor) // 2 * 2)}:{max(2, int(height * factor) // 2 * 2)}" if width and height else "trunc(iw/2)*2:trunc(ih/2)*2"
        frame_args = ["-map", f'0:{meta["video_index"]}', "-vf", f"scale={dims}", "-pix_fmt", "yuv420p"]
        if opts["fps"]:
            frame_args += ["-r", str(opts["fps"]), "-fps_mode", "cfr"]
        else:
            # Null and MP4 muxers must see the same frames in both passes.
            frame_args += ["-fps_mode", "passthrough"]
        frame_args += (["-c:v", "libvpx-vp9", "-deadline", "good", "-cpu-used", "4", "-row-mt", "1"]
                       if fmt == "webm" else ["-c:v", "libx264", "-preset", "medium"])
    if audio:
        codec = {"mp3": "libmp3lame", "wav": "pcm_s16le", "flac": "flac",
                 "opus": "libopus", "webm": "libopus"}.get(fmt, "aac")
        sound_args = ["-map", f'0:{meta["audio_index"]}', "-c:a", codec]
        if opts["rate"]:
            sound_args += ["-ar", str(48000 if codec == "libopus" else opts["rate"])]
        if opts["channels"]:
            sound_args += ["-ac", str(opts["channels"])]
        elif codec in {"libmp3lame", "libopus"}:
            sound_args += ["-ac", "2"]

    bitrate = AUDIO_BITRATES[quality]
    overhead = ["-map_metadata", "-1", "-map_chapters", "-1"]
    if fmt in {"mp4", "m4a"}:
        overhead += ["-movflags", "+faststart"]
    if not target:
        if video:
            crf = (dict(high=18, standard=23, small=29) if fmt != "webm"
                   else dict(high=24, standard=32, small=40))[quality]
            frame_args += ["-crf", str(crf)]
            if fmt == "webm":
                frame_args += ["-b:v", "0"]
        if audio and fmt not in LOSSLESS_AUDIO:
            sound_args += ["-b:a", f"{bitrate}k"]
        run_ffmpeg(source, frame_args + sound_args + overhead + cut, dest, duration, progress, "Converting", input_args=seek)
        return

    budget = int(target * 8 * 0.93 / duration / 1000)
    for attempt in range(3):
        audio_rate = min(bitrate, max(32, budget // 5) if video else budget) if audio else 0
        if fmt == "mp3":
            choices = [b for b in (32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224) if b <= audio_rate]
            audio_rate = choices[-1] if choices else 0
        video_rate = budget - audio_rate
        if (video and video_rate < 32) or (audio and audio_rate < 24):
            break
        sound = sound_args + (["-b:a", f"{audio_rate}k"] if audio else [])
        if video:
            passlog = str(dest.parent / "passlog")
            frames = frame_args + ["-b:v", f"{video_rate}k", "-passlogfile", passlog]
            run_ffmpeg(source, frames + cut + ["-pass", "1", "-an", "-f", "null"], os.devnull, duration,
                       lambda pct, label: progress(pct * 0.38, label), "FFmpeg first pass", input_args=seek)
            frames += ["-pass", "2"]
        else:
            frames = []
        run_ffmpeg(source, frames + sound + overhead + cut, dest, duration,
                   lambda pct, label: progress(38 + pct * 0.61 if video else pct, label),
                   "Retrying the size target" if attempt else "Encoding file", input_args=seek)
        actual = dest.stat().st_size
        if actual <= target:
            return
        budget = int(budget * min(0.9, target / actual * 0.9))
    raise MediaError("The file could not fit the size limit at this duration. Increase the target size.")
