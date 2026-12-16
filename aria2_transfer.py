"""Optional parallel transport for verified direct downloads."""

import re
import secrets
import shutil
import subprocess
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread

import requests

from converter import MediaError
from http_limits import ACCESS_ERRORS, check_download_access
from streamedjams_config import setting

MIN_PARALLEL_BYTES = 2 * 1024 ** 2
BYTE_RANGE = re.compile(r"bytes=(\d{1,12})-(\d{0,12})")


def try_aria2(url, destination, limit, progress, open_url):
    if setting("ARIA2", "1") != "1" or not (tool := shutil.which("aria2c")):
        return False
    try:
        with requests.Session() as session, open_url(session, "GET", url, headers={
            "Range": "bytes=0-0", "Accept-Encoding": "identity",
        }) as response:
            check_download_access(response)
            size = re.fullmatch(r"bytes 0-0/(\d{1,12})", response.headers.get("Content-Range", ""))
            etag = response.headers.get("ETag", "")
            if response.status_code != 206 or not size or not re.fullmatch(r'"[^"\r\n]+"', etag):
                return False
            size = int(size[1])
            if size > limit:
                raise MediaError("The source file exceeds the download limit.")
            if size < MIN_PARALLEL_BYTES:
                return False
    except requests.RequestException:
        return False

    ticket = "/" + secrets.token_urlsafe(24)
    access_denied = Event()

    class Transfer(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def send_media_headers(self, status, length, interval=None):
            self.send_response(status)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(length))
            self.send_header("ETag", etag)
            self.send_header("Accept-Ranges", "bytes")
            if interval:
                self.send_header("Content-Range", interval)
            self.end_headers()

        def do_HEAD(self):
            if self.path != ticket:
                return self.send_error(404)
            self.send_media_headers(200, size)

        def do_GET(self):
            if self.path != ticket:
                return self.send_error(404)
            if access_denied.is_set():
                return self.send_error(403)
            requested = self.headers.get("Range", "")
            match = BYTE_RANGE.fullmatch(requested)
            if requested and not match:
                return self.send_error(416)
            start = int(match[1]) if match else 0
            end = min(int(match[2]), size - 1) if match and match[2] else size - 1
            if start > end:
                return self.send_error(416)
            interval = f"bytes {start}-{end}/{size}"
            length = end - start + 1
            sent_headers = False
            try:
                with requests.Session() as session, open_url(session, "GET", url, headers={
                    "Range": f"bytes={start}-{end}", "If-Match": etag, "Accept-Encoding": "identity",
                }) as response:
                    if response.status_code in ACCESS_ERRORS:
                        access_denied.set()
                        return self.send_error(403)
                    if (response.status_code != 206 or response.headers.get("Content-Range") != interval
                            or response.headers.get("ETag") != etag
                            or response.headers.get("Content-Encoding", "identity") != "identity"):
                        return self.send_error(502)
                    self.send_media_headers(206 if match else 200, length, interval if match else None)
                    sent_headers = True
                    remaining = length
                    for chunk in response.iter_content(128 * 1024):
                        if len(chunk) > remaining:
                            return
                        self.wfile.write(chunk)
                        remaining -= len(chunk)
            except (OSError, requests.RequestException, MediaError):
                if not sent_headers:
                    self.send_error(502)

    try:
        with TemporaryDirectory(dir=destination.parent) as temp, ThreadingHTTPServer(("127.0.0.1", 0), Transfer) as server:
            Thread(target=server.serve_forever, daemon=True).start()
            try:
                progress(None, "Downloading file with aria2")
                result = subprocess.run([
                    tool, "--no-conf", "--no-netrc=true", "--no-proxy=127.0.0.1", "--enable-rpc=false",
                    "--auto-file-renaming=false", "--file-allocation=none", "--continue=true", "--max-tries=2",
                    "--retry-wait=2", "--timeout=30",
                    "--max-connection-per-server=4", "--split=4", "--min-split-size=1M",
                    "--dir=" + temp, "--out=transfer", "--", f"http://127.0.0.1:{server.server_port}{ticket}",
                ], capture_output=True, timeout=1800)
            finally:
                server.shutdown()
            if access_denied.is_set():
                raise MediaError("The source restricted downloads during the transfer.")
            path = Path(temp, "transfer")
            if result.returncode or not path.is_file() or path.stat().st_size != size:
                progress(None, "aria2 did not complete the transfer. Switching to standard HTTP")
                return False
            path.replace(destination)
    except (OSError, subprocess.SubprocessError):
        if access_denied.is_set():
            raise MediaError("The source restricted downloads during the transfer.")
        progress(None, "aria2 could not finish. Switching to standard HTTP")
        return False
    return True
