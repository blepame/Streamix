"""Картинка и звук клипа из записи эфира должны начинаться одновременно."""

import subprocess
import tempfile
import threading
import unittest
from pathlib import Path

from streamix.clips.banner import Banner
from streamix.clips.exporter import export_clip
from streamix.clips.presets import Preset
from streamix.clips.preview import FPS, frames
from streamix.core.environment import find_tool
from streamix.media.probe import probe
from streamix.media.ts import av_shift, seek_args

FFMPEG = find_tool("ffmpeg")
FFPROBE = find_tool("ffprobe")


@unittest.skipUnless(FFMPEG and FFPROBE, "нужны FFmpeg и FFprobe")
class SyncTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        cls.folder = Path(folder.name)
        path = cls.folder / "stream.ts"
        # Как у Twitch: опорный кадр раз в 2 секунды.
        subprocess.run(
            [FFMPEG, "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=30",
             "-f", "lavfi", "-i", "sine=frequency=440", "-t", "30", "-pix_fmt", "yuv420p",
             "-c:v", "libx264", "-g", "60", "-keyint_min", "60", "-sc_threshold", "0",
             "-c:a", "aac", "-f", "mpegts", str(path)], check=True)
        cls.source = probe(FFPROBE, path)

    def check(self, name, start, **options):
        output = self.folder / name
        export_clip(FFMPEG, FFPROBE, self.source, start, 8, output, Preset(), **options)
        self.assertLess(abs(av_shift(FFPROBE, output)), 0.05, name)
        self.assertEqual(list(self.folder.glob("*.part.mp4")), [])
        return probe(FFPROBE, output)

    def test_cut_between_key_frames_is_in_sync(self):
        for start in (3.3, 11.9, 14.5):
            result = self.check(f"cut{int(start * 10)}.mp4", start)
            self.assertAlmostEqual(result.duration, 8, delta=0.15)

    def test_with_banner_and_smart_crop(self):
        advert = self.folder / "ad.mp4"
        subprocess.run([FFMPEG, "-v", "error", "-f", "lavfi", "-i", "color=lime:size=320x180:rate=30",
                        "-t", "2", "-pix_fmt", "yuv420p", str(advert)], check=True)
        result = self.check("banner.mp4", 3.3, banner=Banner(probe(FFPROBE, advert)))
        self.assertAlmostEqual(result.duration, 10, delta=0.2)

    def test_preview_gets_every_frame(self):
        shown = sum(1 for _ in frames(FFMPEG, self.source, 3.3, 4, 160, threading.Event()))
        self.assertAlmostEqual(shown, 4 * FPS, delta=3)

    def test_seek_arguments(self):
        self.assertEqual(seek_args(Path("a.mp4"), 14.5), (["-ss", "14.500"], []))
        self.assertEqual(seek_args(Path("a.TS"), 14.5), (["-ss", "4.500"], ["-ss", "10.000"]))
        self.assertEqual(seek_args(Path("a.ts"), 3), (["-ss", "0.000"], ["-ss", "3.000"]))
