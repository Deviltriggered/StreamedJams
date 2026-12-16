"""Loopback HTTP app for the media downloader and converter."""

import argparse
import json
import logging
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
import uuid
import webbrowser
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from flask import Flask, Response, abort, jsonify, render_template, request, send_file
from waitress import create_server
from yt_dlp.version import RELEASE_GIT_HEAD, __version__ as YTDLP_VERSION

from converter import (AUDIO_BITRATES, MAX_BYTES, OUTPUTS, PRESETS, STICKER_LIMITS, MediaError, clip_bounds, convert,
                       inspect_file, options, preset_mode, require_tools, show_console, sticker_bounds, sticker_frame, video_sticker)
from downloader import (
    MEDIA_SOURCES, commons_session, commons_throttle, direct_info, download, download_yandex_collection,
    inspect_link, open_url, public_document, search_yandex, search_youtube,
)
from local_tools import describe_file, fingerprint_audio, write_image_preview
from media_preview import preview_image, preview_media, remote_preview
from music_tags import FORMATS as TAG_FORMATS, cover_art, jpeg_cover, source_payload, tag_audio, timed_lines
from pdf_tools import (MULTI_FILE, PDF_MAX_BYTES, PDF_MAX_FILES, PDF_MAX_PAGES, TOOLS, arrange_pdf, process_pdf,
                       render_image_thumbnail, render_thumbnails)
from published_recordings import find_recordings
from spotify_source import search_spotify
from streamedjams_config import APP_NAME, SERVICE_ID, setting

TTL = 2 * 60 * 60
app = Flask(__name__)
app.config.update(MAX_CONTENT_LENGTH=MAX_BYTES + 1024 * 1024, TRUSTED_HOSTS=["127.0.0.1", "localhost"])
workspace = tempfile.TemporaryDirectory(prefix=f"{SERVICE_ID}-", ignore_cleanup_errors=True)
executor = ThreadPoolExecutor(max_workers=2)
jobs = {}
lock = threading.RLock()
dialog_lock = threading.Lock()
sticker_frame_slots = threading.BoundedSemaphore(2)
DESKTOP_SOUNDS = {"start": "chimes.wav", "click": "ding.wav", "success": "tada.wav", "error": "chord.wav"}


def reap():
    while True:
        time.sleep(60)
        with lock:
            now = time.monotonic()
            pinned = {job["parent"] for job in jobs.values() if job["state"] in {"queued", "running"}}
            for key, job in list(jobs.items()):
                if key not in pinned and job["state"] in {"done", "error"} and now - job["touched"] > TTL:
                    shutil.rmtree(job["dir"], ignore_errors=True)
                    del jobs[key]


threading.Thread(target=reap, daemon=True).start()


def reserve(kind, parent=None):
    with lock:
        active = sum(job["state"] in {"queued", "running"} for job in jobs.values())
        if active >= 8 or len(jobs) >= 128:
            raise MediaError(f"The queue is full. Wait for a job to finish or restart {APP_NAME}.")
        key = uuid.uuid4().hex
        directory = Path(workspace.name) / key
        directory.mkdir()
        jobs[key] = {"dir": directory, "parent": parent, "state": "queued", "progress": None,
                     "label": "Queued", "kind": kind, "touched": time.monotonic()}
        return key, directory


def launch(key, work):
    job = jobs[key]

    def update(percent, label):
        with lock:
            job.update(state="running", progress=None if percent is None else round(max(0, min(99, percent))),
                       label=label)

    def execute():
        try:
            update(None, "Preparing")
            result = work(update)
        except Exception as exc:
            if isinstance(exc, MediaError):
                message = str(exc)
            elif isinstance(exc, subprocess.TimeoutExpired):
                message = "Reading the file timed out. Try another source file."
            elif isinstance(exc, OSError):
                logging.exception("File operation failed")
                message = "Could not read or write the file. Check disk space and file access."
            else:
                logging.exception("Media job failed")
                message = f"Could not process the media. Check the {APP_NAME} console for details."
            shutil.rmtree(job["dir"], ignore_errors=True)
            with lock:
                job.update(state="error", error=message, touched=time.monotonic())
        else:
            with lock:
                job.update(state="done", progress=100, result=result, touched=time.monotonic())

    executor.submit(execute)


def completed(key, kind):
    with lock:
        job = jobs.get(key)
        if not job or job["state"] != "done" or job["kind"] != kind:
            raise MediaError("The source is no longer available. Choose the file or check the link again.")
        job["touched"] = time.monotonic()
        return job["result"]


def public_result(result):
    return {key: value for key, value in result.items() if not key.startswith("_")}


def json_data():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        raise MediaError("The request must contain JSON settings.")
    return data


def required_text(data, name):
    value = data.get(name)
    if not isinstance(value, str) or not value.strip():
        raise MediaError("Fill in the required fields.")
    return value.strip()


def output_options(data, mode, needed):
    raw = data.get("output")
    if raw is None and not needed:
        return None
    if not isinstance(raw, dict):
        raise MediaError("Choose output settings.")
    return options(raw, mode)


def safe_stem(name):
    stem = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name)
    return stem[:110].strip(" .") or "media"


def stage_files(kind, files, limit, suffix, size_error):
    key, directory = reserve(kind)
    paths = []
    count = 0
    try:
        for i, file in enumerate(files):
            path = directory / f"input-{i}{suffix}"
            start = count
            with path.open("wb") as target:
                while chunk := file.stream.read(1024 * 1024):
                    count += len(chunk)
                    if count > limit:
                        raise MediaError(size_error)
                    target.write(chunk)
            if count == start:
                raise MediaError("One of the input files is empty.")
            paths.append(path)
    except Exception:
        with lock:
            jobs.pop(key)
        shutil.rmtree(directory, ignore_errors=True)
        raise
    return key, directory, paths


def save_result(directory, title, source, mode, settings, progress, meta=None):
    if settings:
        ext = settings["format"]
        dest = directory / f"result.{ext}"
        convert(source, dest, mode, settings, progress, meta=meta)
        if settings.get("clip") and inspect_file(dest)["kind"] != "video":
            raise MediaError("The selected interval contains no video frames. Choose a longer clip.")
    else:
        ext = source.suffix.lstrip(".")
        dest = source.rename(directory / ("result." + ext))
    for path in directory.iterdir():
        if path != dest and path.is_file():
            path.unlink()
    return {"name": f"{safe_stem(title)}.{ext}", "size": dest.stat().st_size, "_file": dest,
            "offer_png": not settings and ext.lower() == "webp"}


def desktop_dialog(action, *args):
    if not dialog_lock.acquire(blocking=False):
        raise MediaError("A file dialog is already open on the desktop.")
    try:
        script = Path(__file__).with_name("desktop_dialog.py")
        result = subprocess.run([sys.executable, "-I", str(script), action, *args], capture_output=True, timeout=300,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if result.returncode:
            raise MediaError("The desktop file dialog is unavailable. You can still upload smaller files in the browser.")
        if selected := json.loads(result.stdout):
            return Path(selected).resolve()
        raise MediaError("File selection canceled.")
    except subprocess.TimeoutExpired as exc:
        raise MediaError("The file dialog timed out. Open it again to choose a file.") from exc
    finally:
        dialog_lock.release()


def file_signature(path):
    try:
        info = path.stat()
    except FileNotFoundError:
        return None
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


def commit_output(staged, destination, expected):
    if file_signature(destination) != expected:
        raise MediaError("The destination changed after it was selected. Choose it again before saving.")
    os.replace(staged, destination)


@app.before_request
def local_post():
    if request.method == "POST":
        origin = request.headers.get("Origin")
        from_app = any(request.headers.get(name) == "1" for name in ("X-StreamedJams", "X-Mediaforma"))
        if not from_app or (origin and origin != request.host_url.rstrip("/")):
            return jsonify(error=f"Send the request from the {APP_NAME} page."), 403


@app.after_request
def response_headers(response):
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Content-Security-Policy"] = ("default-src 'self'; img-src 'self' data:; frame-src https://www.youtube-nocookie.com; "
                                                  "base-uri 'none'; frame-ancestors 'none'; form-action 'self'")
    if request.path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store"
    return response


@app.errorhandler(MediaError)
def invalid_media(exc):
    return jsonify(error=str(exc)), 400


def desktop_sound(event):
    custom = Path(setting("WIN95_MEDIA") or Path(__file__).with_name("windows95-media")).resolve()
    roots = [(custom, ("The Microsoft Sound.wav", "chimes.wav") if event == "start" else (DESKTOP_SOUNDS[event],))]
    if os.name == "nt" and (windows := os.environ.get("WINDIR")):
        roots.append((Path(windows) / "Media", (DESKTOP_SOUNDS[event],)))
    for directory, names in roots:
        for name in names:
            path = directory / name
            try:
                if path.is_file() and 12 < path.stat().st_size <= 2 * 1024 * 1024:
                    with path.open("rb") as sample:
                        header = sample.read(12)
                    if header[:4] == b"RIFF" and header[8:] == b"WAVE":
                        return path
            except OSError:
                continue
    return None


@app.context_processor
def desktop_assets():
    return {"app_name": APP_NAME, "desktop_sound_events": " ".join(event for event in DESKTOP_SOUNDS if desktop_sound(event))}


@app.get("/api/desktop-sound/<event>")
def desktop_sound_file(event):
    path = desktop_sound(event) if event in DESKTOP_SOUNDS else None
    if not path:
        abort(404)
    response = send_file(path, mimetype="audio/wav")
    response.headers["Cross-Origin-Resource-Policy"] = "same-origin"
    return response


@app.errorhandler(413)
def too_big(_):
    message = "The input files exceed the 256 MiB total limit." if request.path.startswith("/api/pdf") else "The file exceeds 2 GiB."
    return jsonify(error=message), 413


@app.get("/")
@app.get("/convert")
def page():
    return render_template("index.html", page="convert" if request.path == "/convert" else "download",
                           windows_console=os.name == "nt",
                           media_sources=MEDIA_SOURCES,
                           ytdlp_source_ref=RELEASE_GIT_HEAD or "master",
                           audio_bitrates=AUDIO_BITRATES, conversion_presets=PRESETS,
                           ffmpeg=bool(shutil.which("ffmpeg") and shutil.which("ffprobe")))


@app.get("/pdf")
def pdf_page():
    return render_template("pdf.html", page="pdf", tools=TOOLS, max_files=PDF_MAX_FILES)


@app.get("/api/health")
def health():
    return jsonify(service=SERVICE_ID)


@app.post("/api/pdf")
def pdf_job():
    request.max_content_length = PDF_MAX_BYTES + 1024 * 1024
    data = json_data() if request.is_json else request.form.to_dict()
    operation = data.get("operation")
    if not isinstance(operation, str) or operation not in TOOLS:
        raise MediaError("Choose a PDF tool.")
    parent = required_text(data, "source") if request.is_json else None
    if parent:
        preview = completed(parent, "pdf-preview")
        indices = data.get("indices")
        if (not isinstance(indices, list) or len(indices) > PDF_MAX_FILES
                or any(type(index) is not int or not 0 <= index < len(preview["_paths"]) for index in indices)
                or len(set(indices)) != len(indices)):
            raise MediaError("Check the selected file order.")
        files = [preview["_paths"][index] for index in indices]
    else:
        files = [file for file in request.files.getlist("files") if file.filename]
    minimum = 2 if operation == "merge" else 1
    maximum = PDF_MAX_FILES if operation in MULTI_FILE else 1
    if not minimum <= len(files) <= maximum:
        raise MediaError(f"Choose {minimum} to {maximum} files." if maximum > 1 else "Choose one PDF.")
    settings = {name: value for name, value in data.items() if isinstance(value, str)}
    if parent:
        key, directory = reserve("output", parent)
        paths = files
    else:
        key, directory, paths = stage_files("output", files, PDF_MAX_BYTES, ".upload",
                                            "The input files exceed the 256 MiB total limit.")

    def work(progress):
        size_before = sum(path.stat().st_size for path in paths)
        dest = process_pdf(operation, paths, settings, directory, progress)
        if not parent:
            for path in paths:
                path.unlink()
        return {"name": dest.name, "size": dest.stat().st_size, "original_size": size_before, "_file": dest}

    launch(key, work)
    return jsonify(id=key), 202


@app.post("/api/pdf/preview")
def pdf_preview():
    request.max_content_length = PDF_MAX_BYTES + 1024 * 1024
    if request.is_json:
        data = json_data()
        source_id = required_text(data, "source")
        password = data.get("password")
        if not isinstance(password, str) or not 1 <= len(password.encode("utf-8")) <= 127:
            raise MediaError("Enter a password between 1 and 127 bytes.")
        preview = completed(source_id, "pdf-preview")
        index = data.get("index")
        if preview["_images"] or type(index) is not int or not 0 <= index < len(preview["_paths"]):
            raise MediaError("Choose a protected PDF to preview.")
        key, directory = reserve("pdf-preview", source_id)

        def unlock_preview(progress):
            count = render_thumbnails(preview["_paths"][index], directory, progress, password=password)
            return {"count": count, "max_pages": PDF_MAX_PAGES, "_thumbnail_dir": directory}

        launch(key, unlock_preview)
        return jsonify(id=key), 202

    source = request.files.get("file")
    legacy = source is not None
    files = [file for file in ([source] if legacy else request.files.getlist("files")) if file.filename]
    if not 1 <= len(files) <= PDF_MAX_FILES:
        raise MediaError(f"Choose 1 to {PDF_MAX_FILES} files.")
    images = not legacy and request.form.get("kind") == "images"
    names = [file.filename for file in files]
    key, directory, paths = stage_files("pdf-preview", files, PDF_MAX_BYTES, ".upload", "Files exceed 256 MiB total.")

    def work(progress):
        entries = []
        total = 0
        for index, (path, title) in enumerate(zip(paths, names)):
            folder = directory / str(index)
            folder.mkdir()
            try:
                progress(None, f"Previewing file {index + 1} of {len(paths)}")
                count = (render_image_thumbnail(path, folder) if images
                         else render_thumbnails(path, folder, progress, limit=PDF_MAX_PAGES - total))
                total += count
                entries.append({"title": title, "count": count})
            except MediaError as exc:
                if legacy:
                    raise
                entries.append({"title": title, "count": 0, "error": str(exc)})
        return {"files": entries, "count": entries[0]["count"], "title": entries[0]["title"],
                "max_pages": PDF_MAX_PAGES, "_paths": paths, "_images": images, "_thumbnail_dir": directory}

    launch(key, work)
    return jsonify(id=key), 202


@app.get("/api/pdf/preview/<key>/<int:index>")
@app.get("/api/pdf/preview/<key>/<int:document>/<int:index>")
def pdf_thumbnail(key, index, document=0):
    result = completed(key, "pdf-preview")
    entries = result.get("files")
    if document >= (len(entries) if entries else 1):
        return jsonify(error="File not found."), 404
    count = entries[document]["count"] if entries else result["count"]
    if index >= count:
        return jsonify(error="Page not found."), 404
    directory = result["_thumbnail_dir"] / str(document) if entries else result["_thumbnail_dir"]
    return send_file(directory / f"thumb-{index}.jpg", mimetype="image/jpeg")


@app.post("/api/pdf/arrange")
def pdf_arrange():
    data = json_data()
    parent = required_text(data, "source")
    preview = completed(parent, "pdf-preview")
    index = data.get("index", 0)
    if not preview.get("files") or preview["_images"] or type(index) is not int or not 0 <= index < len(preview["files"]):
        raise MediaError("Choose a PDF with pages to organize.")
    entry = preview["files"][index]
    layout = data.get("pages")
    key, directory = reserve("output", parent)

    def work(progress):
        dest = directory / "organized.pdf"
        arrange_pdf(preview["_paths"][index], entry["count"], layout, dest, progress)
        return {"name": f'{safe_stem(Path(entry["title"]).stem)}-organized.pdf',
                "size": dest.stat().st_size, "_file": dest}

    launch(key, work)
    return jsonify(id=key), 202


@app.post("/api/inspect")
def analyze():
    data = json_data()
    url = required_text(data, "url")
    key, _ = reserve("inspect")

    def work(progress):
        progress(None, "Checking available formats")
        result = inspect_link(url, progress=progress)
        if playable := preview_media(result):
            result["preview_kind"] = playable["kind"]
        if preview_image(result):
            result["preview_image"] = True
        return result

    launch(key, work)
    return jsonify(id=key), 202


@app.post("/api/search")
def search_source():
    data = json_data()
    query = required_text(data, "query")
    platform = required_text(data, "platform")
    if len(query) > 200:
        raise MediaError("Enter a title of up to 200 characters.")
    if platform not in {"yandex-music", "spotify", "youtube"}:
        raise MediaError("Choose Yandex Music, Spotify, or YouTube to search by title. Other sources accept direct links.")
    key, _ = reserve("search")

    def work(progress):
        progress(None, "Searching by title")
        if platform == "yandex-music":
            return search_yandex(query)
        if platform == "spotify":
            return search_spotify(query)
        return search_youtube(query)

    launch(key, work)
    return jsonify(id=key), 202


@app.post("/api/recordings")
def published_recording_search():
    parent = required_text(json_data(), "source")
    source = completed(parent, "inspect")
    if not source.get("can_find_recording"):
        raise MediaError("Check a Spotify or Yandex Music track with complete metadata first.")
    key, _ = reserve("inspect", parent)

    def work(progress):
        result = find_recordings(source, open_url, direct_info, progress,
                                 commons_session=commons_session, commons_throttle=commons_throttle)
        if result.get("_published_files"):
            result["preview_kind"] = "audio"
            if source.get("_music_tags"):
                result.update(music_tags=True, _music_tags=source["_music_tags"])
        return result

    launch(key, work)
    return jsonify(id=key), 202


@app.post("/api/youtube-recordings")
def youtube_recording_search():
    parent = required_text(json_data(), "source")
    source = completed(parent, "inspect")
    if source["source"] != "Yandex Music" or not source.get("can_find_youtube"):
        raise MediaError("Check an unavailable Yandex Music track first.")
    key, _ = reserve("search", parent)

    def work(progress):
        progress(None, "Looking for the track on YouTube Music")
        return search_youtube(f"{source['title']} {source['artist']}"[:200], reference=source)

    launch(key, work)
    return jsonify(id=key), 202


@app.post("/api/upload")
def upload():
    file = request.files.get("file")
    if not file or not file.filename:
        raise MediaError("Choose a media file.")
    key, directory, paths = stage_files("upload", [file], MAX_BYTES, ".media", "The file exceeds 2 GiB.")
    def work(progress):
        return inspect_local(paths[0], file.filename, directory, progress)

    launch(key, work)
    return jsonify(id=key), 202


@app.post("/api/desktop-file")
def local_desktop_file():
    key, directory = reserve("upload")

    def work(progress):
        progress(None, "Choose a file in the desktop dialog")
        path = desktop_dialog("open")
        if not path.is_file():
            raise MediaError("Choose an existing media file.")
        return inspect_local(path, path.name, directory, progress, desktop=True)

    launch(key, work)
    return jsonify(id=key), 202


def inspect_local(path, title, directory, progress, *, desktop=False):
    progress(None, "Reading source details")
    meta = inspect_file(path)
    result = {**meta, "title": title, "_file": path, "details": describe_file(path, meta),
              "presets": {preset: mode for preset in PRESETS if (mode := preset_mode(preset, meta))},
              "can_fingerprint": "audio" in meta["modes"] and bool(shutil.which("fpcalc"))}
    if desktop:
        result.update(local_path=str(path), _signature=file_signature(path))
    if meta["kind"] == "image":
        thumbnail = directory / "preview.webp"
        try:
            write_image_preview(path, thumbnail, meta["format"])
        except (OSError, ValueError):
            pass
        else:
            result.update(local_preview=True, _image_preview=thumbnail)
    return result


def check_local_source(meta):
    if meta.get("local_path") and file_signature(meta["_file"]) != meta["_signature"]:
        raise MediaError("The source file changed. Choose it again.")


@app.post("/api/convert")
def local_convert():
    data = json_data()
    parent, mode = required_text(data, "source"), required_text(data, "mode")
    meta = completed(parent, "upload")
    if mode not in meta["modes"]:
        raise MediaError("The source has no tracks for the selected media type.")
    settings = output_options(data, mode, needed=True)
    console = data.get("console") is True and (mode != "image" or settings.get("preset") == "telegram-video")
    if settings.get("preset") == "telegram-video":
        sticker_bounds(meta, settings)
    if clip := settings.get("clip"):
        clip_bounds(clip, meta.get("duration"))
    key, directory = reserve("output", parent)

    def work(progress):
        destination = None
        if meta["size"] > MAX_BYTES:
            name = f"{safe_stem(Path(meta['title']).stem)}-converted.{settings['format']}"
            progress(None, "Choose where to save the converted file")
            target = desktop_dialog("save", name, "." + settings["format"])
            if target.suffix.lower() != "." + settings["format"]:
                raise MediaError(f"Use the .{settings['format']} extension for the destination.")
            if target == meta["_file"] or target.exists() and target.samefile(meta["_file"]):
                raise MediaError("Choose a different destination to preserve the source.")
            destination = (target, file_signature(target))
        return render_local_output(directory, parent, meta, mode, settings, progress, console=console, destination=destination)

    launch(key, work)
    return jsonify(id=key), 202


def render_local_output(directory, parent, meta, mode, settings, progress, *, console=False, destination=None):
    check_local_source(meta)
    title = Path(meta["title"]).stem
    source = meta["_file"]
    token = show_console.set(console)
    try:
        if limit := STICKER_LIMITS.get(settings.get("preset")):
            result = save_result(directory, title, source, mode, settings, progress, meta)
            return {**result, "sticker_limit": limit, "sticker_kind": mode, "sticker_source": parent,
                    "sticker_video": settings["preset"] == "telegram-video",
                    "desktop_save": destination is not None, "_destination": destination,
                    "_sticker_source": parent, "_sticker_settings": settings, "_console": console}
        if destination:
            target, signature = destination
            with tempfile.TemporaryDirectory(dir=target.parent) as folder:
                result = save_result(Path(folder), title, source, mode, settings, progress, meta)
                commit_output(result.pop("_file"), target, signature)
            return {**result, "name": target.name, "saved_path": str(target)}
        return save_result(directory, title, source, mode, settings, progress, meta)
    finally:
        show_console.reset(token)


@app.post("/api/sticker-preview")
def local_sticker_preview():
    data = json_data()
    parent = required_text(data, "source")
    meta = completed(parent, "upload")
    mode = "image" if meta["kind"] == "image" else "silent"
    if not (meta["kind"] == "video" or meta.get("animated")):
        raise MediaError("Choose a video or an animated image.")
    settings = options({"preset": "telegram-video", "start": data.get("start", 0), "end": data.get("end")}, mode)
    sticker_bounds(meta, settings)
    key, directory = reserve("sticker-preview", parent)

    def work(progress):
        check_local_source(meta)
        path = directory / "preview.webm"
        video_sticker(meta["_file"], path, meta, progress, settings, preview=True)
        return {"_file": path, "url": f"/api/sticker-preview/{key}"}

    launch(key, work)
    return jsonify(id=key), 202


@app.get("/api/sticker-source/<key>")
def sticker_source_file(key):
    meta = completed(key, "upload")
    mime = {"mov": "video/mp4", "mp4": "video/mp4", "webm": "video/webm", "ogg": "video/ogg"}.get(meta["format"])
    if meta["kind"] != "video" or not mime:
        abort(415)
    check_local_source(meta)
    response = send_file(meta["_file"], mimetype=mime, conditional=True)
    response.headers["Cross-Origin-Resource-Policy"] = "same-origin"
    return response


@app.get("/api/sticker-frame/<key>")
def sticker_source_frame(key):
    meta = completed(key, "upload")
    second = request.args.get("time", type=float)
    duration = meta.get("duration") or 0
    if not (meta["kind"] == "video" or meta.get("animated")) or second is None or not math.isfinite(second):
        abort(400)
    if second < 0 or (duration and second > duration):
        abort(400)
    if not sticker_frame_slots.acquire(blocking=False):
        abort(503)
    try:
        check_local_source(meta)
        second = min(second, max(0, duration - 0.1)) if duration else second
        payload = sticker_frame(meta["_file"], meta, second)
    except subprocess.TimeoutExpired as exc:
        raise MediaError("The preview took too long. Try another point on the timeline.") from exc
    finally:
        sticker_frame_slots.release()
    return Response(payload, mimetype="image/png", headers={"Cross-Origin-Resource-Policy": "same-origin"})


@app.get("/api/sticker-preview/<key>")
def sticker_preview_file(key):
    return send_file(completed(key, "sticker-preview")["_file"], mimetype="video/webm")


@app.post("/api/sticker-fit")
def fit_sticker():
    data = json_data()
    original = completed(required_text(data, "source"), "output")
    variant = required_text(data, "variant")
    if not original.get("sticker_limit") or variant not in ({"fit", "fps"} if original["sticker_video"] else {"fit"}):
        raise MediaError("Choose an available sticker adjustment.")
    parent = original["_sticker_source"]
    meta = completed(parent, "upload")
    key, directory = reserve("output", parent)

    def work(progress):
        return render_local_output(directory, parent, meta, original["sticker_kind"],
                                   {**original["_sticker_settings"], "variant": variant}, progress,
                                   console=original["_console"], destination=original["_destination"])

    launch(key, work)
    return jsonify(id=key), 202


@app.post("/api/sticker-save")
def save_desktop_sticker():
    with lock:
        result = completed(required_text(json_data(), "source"), "output")
        if "saved_path" in result:
            return jsonify(saved_path=result["saved_path"])
        if not (destination := result.get("_destination")):
            raise MediaError("No desktop destination was selected.")
        target, signature = destination
        with tempfile.TemporaryDirectory(dir=target.parent) as folder:
            staged = Path(folder) / target.name
            shutil.copyfile(result["_file"], staged)
            commit_output(staged, target, signature)
        result["saved_path"] = str(target)
    return jsonify(saved_path=str(target))


@app.post("/api/fingerprint")
def local_fingerprint():
    parent = required_text(json_data(), "source")
    meta = completed(parent, "upload")
    if "audio" not in meta["modes"]:
        raise MediaError("Choose a local audio or video file with an audio track.")
    key, _ = reserve("fingerprint", parent)

    def work(progress):
        progress(None, "Calculating audio fingerprint")
        return fingerprint_audio(meta["_file"])

    launch(key, work)
    return jsonify(id=key), 202


@app.post("/api/result-to-png")
def result_to_png():
    parent = required_text(json_data(), "source")
    original = completed(parent, "output")
    if not original.get("offer_png"):
        raise MediaError("Save an original WebP image first.")
    key, directory = reserve("output", parent)
    settings = options({"preset": "webp-png"}, "image")

    def work(progress):
        result = save_result(directory, Path(original["name"]).stem, original["_file"], "image", settings, progress)
        return {**result, "original_webp_url": f"/api/file/{parent}"}

    launch(key, work)
    return jsonify(id=key), 202


@app.get("/api/local-preview/<key>")
def local_image_preview(key):
    result = completed(key, "upload")
    if not result.get("_image_preview"):
        return jsonify(error="Preview unavailable."), 404
    response = send_file(result["_image_preview"], mimetype="image/webp")
    response.headers["Cross-Origin-Resource-Policy"] = "same-origin"
    return response


@app.post("/api/download")
def remote_download():
    data = json_data()
    parent, mode, choice = (required_text(data, key) for key in ("source", "mode", "choice"))
    info = completed(parent, "inspect")
    if not any(f["key"] == choice for f in info["formats"].get(mode, [])):
        raise MediaError("Choose an available format from the results.")
    if collection := info.get("music_collection"):
        selected = data.get("tracks")
        if (not isinstance(selected, list) or not 1 <= len(selected) <= collection["limit"]
                or any(type(index) is not int or not 1 <= index <= len(collection["tracks"]) for index in selected)
                or len(set(selected)) != len(selected)):
            raise MediaError(f"Choose up to {collection['limit']} tracks from the collection.")
        tracks = [collection["tracks"][index - 1] for index in sorted(selected)]
        key, directory = reserve("output", parent)

        def save_collection(progress):
            archive, saved = download_yandex_collection(info, tracks, choice, directory, progress)
            result = save_result(directory, info["title"], archive, mode, None, progress)
            return {**result, "saved_tracks": saved, "requested_tracks": len(tracks)}

        launch(key, save_collection)
        return jsonify(id=key), 202
    if "publications" in info and choice not in info.get("_published_files", {}):
        raise MediaError("The publisher declined the file request. Open the publication to check its download options.")
    settings = output_options(data, mode, needed=False)
    if settings and (clip := settings.get("clip")):
        clip_bounds(clip, info.get("duration"))
    tags = info.get("_music_tags") if data.get("music_tags") is True and mode == "audio" else None
    if info.get("publications", {}).get(choice, {}).get("match") == "alternate":
        tags = None
    title = (info.get("publications", {}).get(choice, {}).get("title")
             or info.get("_social_files", {}).get(choice, {}).get("title", info["title"]))
    key, directory = reserve("output", parent)

    def work(progress):
        def segment(value, label, base, span):
            progress(base + value * span / 100 if value is not None else None, label)

        source = download(info, mode, choice, directory,
                          lambda value, label: segment(value, label, 0, 60 if settings else 99))
        lyrics, embedded_cover = source_payload(source) if tags else ("", None)
        result = save_result(directory, title, source, mode, settings,
                             lambda value, label: segment(value, label, 60, 39))
        if tags and result["_file"].suffix in TAG_FORMATS:
            progress(99, "Writing music tags")
            cover = (jpeg_cover(embedded_cover) if embedded_cover else None) or cover_art(tags.get("cover"), public_document)
            tag_audio(result["_file"], tags, cover, lyrics)
            result["size"] = result["_file"].stat().st_size
            if settings and settings["target"] and result["size"] > settings["target"]:
                raise MediaError("The tagged file exceeds the target size. Increase the target or disable music tags.")
        if lyrics:
            ext = "lrc" if timed_lines(lyrics) else "txt"
            sidecar = directory / f"lyrics.{ext}"
            sidecar.write_text(lyrics, encoding="utf-8")
            result["_lyrics"] = sidecar
        return result

    launch(key, work)
    return jsonify(id=key), 202


@app.get("/api/job/<key>")
def status(key):
    with lock:
        job = jobs.get(key)
        if not job:
            return jsonify(error="This job is no longer available. Start the operation again."), 404
        job["touched"] = time.monotonic()
        payload = {name: job[name] for name in ("state", "progress", "label", "error") if name in job}
        if job["state"] == "done":
            payload["result"] = public_result(job["result"])
            if job["kind"] == "output":
                if job["result"].get("_file"):
                    payload["result"]["url"] = f"/api/file/{key}"
                if job["result"].get("_lyrics"):
                    payload["result"]["lyrics_url"] = f"/api/file/{key}/lyrics"
        return jsonify(payload)


@app.get("/api/file/<key>")
def result_file(key):
    result = completed(key, "output")
    if not result.get("_file"):
        abort(404)
    return send_file(result["_file"], as_attachment=True, download_name=result["name"])


@app.get("/api/file/<key>/lyrics")
def result_lyrics(key):
    result = completed(key, "output")
    if not (lyrics := result.get("_lyrics")):
        abort(404)
    return send_file(lyrics, as_attachment=True, download_name=f"{Path(result['name']).stem}{lyrics.suffix}",
                     mimetype="text/plain")


@app.get("/api/preview/<key>/<kind>")
def inspect_preview(key, kind):
    info = completed(key, "inspect")
    if kind == "poster":
        asset = preview_image(info)
    elif kind == "media":
        asset = preview_media(info, request.args.get("choice"))
    else:
        asset = None
    if not asset:
        return jsonify(error="Preview unavailable."), 404
    return remote_preview(asset, request.headers.get("Range"))


def existing_service(url):
    try:
        with urllib.request.urlopen(f"{url}/api/health", timeout=1) as response:
            payload = json.loads(response.read(1024))
            return response.status == 200 and isinstance(payload, dict) and payload.get("service") == SERVICE_ID
    except (OSError, ValueError):
        return False


def main():
    parser = argparse.ArgumentParser(description=f"Run {APP_NAME} locally")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--open", action="store_true", help=f"Open {APP_NAME} in your browser")
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("The port must be between 1 and 65535.")
    url = f"http://127.0.0.1:{args.port}"
    if args.open and existing_service(url):
        webbrowser.open(url)
        return 0
    try:
        require_tools()
    except MediaError as exc:
        print(exc)
    try:
        server = create_server(app, host="127.0.0.1", port=args.port,
                               max_request_body_size=app.config["MAX_CONTENT_LENGTH"])
    except OSError as exc:
        print(f"Could not start {APP_NAME} at {url}. {exc}", flush=True)
        return 1
    print(f"{APP_NAME}: {url}", flush=True)
    if args.open:
        threading.Thread(target=webbrowser.open, args=(url,), daemon=True).start()
    server.run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
