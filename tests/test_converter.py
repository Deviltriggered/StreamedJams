import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from PIL import Image

from converter import MediaError, convert, inspect_file, options, video_sticker


def frame_count(path):
    streams = subprocess.check_output(
        ["ffprobe", "-v", "error", "-select_streams", "v:0", "-count_frames",
         "-show_entries", "stream=nb_read_frames", "-of", "json", str(path)]
    )
    return int(json.loads(streams)["streams"][0]["nb_read_frames"])


def first_pixel(path):
    return subprocess.check_output(
        ["ffmpeg", "-v", "error", "-i", str(path), "-frames:v", "1",
         "-vf", "crop=2:2,scale=1:1,format=rgb24", "-f", "rawvideo", "-"]
    )


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg and FFprobe required")
class VideoSizeTest(unittest.TestCase):
    def test_mp4_size_limit_preserves_variable_frame_count(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "variable.mp4"
            target = Path(folder) / "result.mp4"
            subprocess.run(
                ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=320x240:r=30",
                 "-t", "4", "-vf", r"select=lt(mod(n\,9)\,3)", "-fps_mode", "vfr", "-c:v",
                 "libx264", str(source)],
                check=True,
            )
            settings = options({"format": "mp4", "target": 0.1}, "silent")
            convert(source, target, "silent", settings, lambda *_: None)
            self.assertLessEqual(target.stat().st_size, settings["target"])
            self.assertEqual(frame_count(target), frame_count(source))

    def test_webm_preset_copies_video_and_audio_packets(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "source.webm"
            target = Path(folder) / "result.mp4"
            subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=96x64:r=15",
                            "-f", "lavfi", "-i", "sine=frequency=440", "-t", "1",
                            "-c:v", "libvpx-vp9", "-c:a", "libopus", str(source)], check=True)
            convert(source, target, "video", options({"preset": "webm-mp4"}, "video"), lambda *_: None)
            for stream in ("a:0", "v:0"):
                def hashes(path):
                    raw = subprocess.check_output(["ffprobe", "-v", "error", "-select_streams", stream, "-show_packets",
                                                   "-show_data_hash", "sha256", "-show_entries", "packet=data_hash",
                                                   "-of", "json", str(path)])
                    return [p["data_hash"] for p in json.loads(raw)["packets"]]

                self.assertEqual(hashes(source), hashes(target))

    def test_telegram_video_preset_trims_and_removes_sound(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "source.mp4"
            target = Path(folder) / "sticker.webm"
            subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=c=red:s=144x80:r=60",
                            "-f", "lavfi", "-i", "sine=frequency=440", "-t", "4",
                            "-c:v", "libx264", "-c:a", "aac", str(source)], check=True)
            convert(source, target, "silent", options({"preset": "telegram-video"}, "silent"), lambda *_: None)
            data = json.loads(subprocess.check_output(["ffprobe", "-v", "error", "-show_streams", "-show_format",
                                                       "-of", "json", str(target)]))
            self.assertEqual(len(data["streams"]), 1)
            video = data["streams"][0]
            self.assertEqual((video["codec_name"], video["width"], video["height"], video["r_frame_rate"]),
                             ("vp9", 512, 512, "30/1"))
            self.assertEqual(video["tags"]["alpha_mode"], "1")
            self.assertEqual(float(data["format"]["duration"]), 3)
            self.assertLessEqual(target.stat().st_size, 256000)

    def test_telegram_preview_and_export_use_the_selected_interval(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "two-colors.mp4"
            subprocess.run(
                ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=red:s=64x64:r=30:d=2",
                 "-f", "lavfi", "-i", "color=blue:s=64x64:r=30:d=2",
                 "-filter_complex", "concat=n=2:v=1:a=0", "-c:v", "libx264", str(source)],
                check=True,
            )
            settings = options({"preset": "telegram-video", "start": 2.2, "end": 3.2}, "silent")
            with self.assertRaises(MediaError):
                options({"preset": "telegram-video", "start": 0.4, "end": 3.5}, "silent")
            for preview in (True, False):
                target = Path(folder) / f"fragment-{preview}.webm"
                video_sticker(source, target, inspect_file(source), lambda *_: None, settings, preview=preview)
                self.assertEqual(frame_count(target), 30)
                red, _, blue = first_pixel(target)
                self.assertGreater(blue - red, 200)

            target = Path(folder) / "clipped.mp4"
            settings = options({"format": "mp4", "target": 0.1, "clip": {"start": 2.2, "end": 3.2}}, "silent")
            convert(source, target, "silent", settings, lambda *_: None)
            self.assertEqual(frame_count(target), 30)
            red, _, blue = first_pixel(target)
            self.assertGreater(blue - red, 200)
            self.assertLessEqual(target.stat().st_size, settings["target"])

    def test_flac_roundtrip_preserves_24_bit_pcm(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "source.wav"
            flac = Path(folder) / "lossless.flac"
            restored = Path(folder) / "restored.wav"
            subprocess.run(
                ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=sample_rate=48000:duration=0.2",
                 "-af", "volume=0.35", "-c:a", "pcm_s24le", str(source)], check=True
            )
            for before, after, preset in ((source, flac, "wav-flac"), (flac, restored, "flac-wav")):
                convert(before, after, "audio", options({"preset": preset}, "audio"), lambda *_: None)
            def pcm(path):
                return subprocess.check_output(["ffmpeg", "-v", "error", "-i", str(path), "-f", "s24le", "-"])

            self.assertEqual(pcm(source), pcm(restored))


class ImagePresetTest(unittest.TestCase):
    def test_png_to_lossless_webp_preserves_fully_transparent_pixels(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "source.png"
            target = Path(folder) / "result.webp"
            image = Image.new("RGBA", (10, 10), (32, 113, 241, 0))
            image.putpixel((0, 0), (11, 213, 55, 220))
            image.save(source)
            convert(source, target, "image", options({"preset": "png-webp"}, "image"), lambda *_: None)
            with Image.open(target) as encoded:
                self.assertEqual(encoded.convert("RGBA").tobytes(), image.tobytes())

    def test_animated_webp_preserves_decoded_frames_and_timing(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "source.webp"
            target = Path(folder) / "result.png"
            first = Image.new("RGBA", (60, 48), (255, 140, 0, 85))
            second = Image.new("RGBA", (60, 48), (0, 90, 245, 150))
            first.save(source, lossless=True, save_all=True, append_images=[second], duration=[100, 210], loop=2)
            convert(source, target, "image", options({"preset": "webp-png"}, "image"), lambda *_: None)
            with Image.open(source) as webp, Image.open(target) as png:
                self.assertEqual((png.n_frames, png.info["loop"]), (2, 2))
                for frame in range(2):
                    webp.seek(frame)
                    png.seek(frame)
                    self.assertEqual(webp.convert("RGBA").tobytes(), png.convert("RGBA").tobytes())
                    self.assertEqual(webp.info["duration"], png.info["duration"])
