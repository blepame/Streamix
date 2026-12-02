import subprocess
import tempfile
import threading
import unittest
from dataclasses import replace
from pathlib import Path

import numpy as np

from streamix.clips.banner import Banner
from streamix.clips.exporter import export_clip, make_thumbnail
from streamix.clips.presets import BUILTIN, Preset, PresetManager
from streamix.clips.preview import frames, grab_frame
from streamix.clips.smart import window_position
from streamix.core.environment import find_tool
from streamix.media.probe import probe

FFMPEG = find_tool("ffmpeg")
FFPROBE = find_tool("ffprobe")


class PresetTest(unittest.TestCase):
    def test_save_reload_and_reset(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "presets.json"
            manager = PresetManager(path)
            manager.save(Preset("Мой", "crop", zoom=1.5))
            manager.save(replace(BUILTIN[0], zoom=2.0))
            again = PresetManager(path)
            self.assertEqual(again.get("Мой").zoom, 1.5)
            self.assertEqual(again.get(BUILTIN[0].name).zoom, 2.0)
            self.assertEqual(len(again.names()), len(BUILTIN) + 1)
            again.remove(BUILTIN[0].name)
            again.remove("Мой")
            self.assertEqual(again.get(BUILTIN[0].name).zoom, 1.0)
            self.assertEqual(len(again.names()), len(BUILTIN))

    def test_bad_values(self):
        preset = Preset("  ", "??", zoom=99, background="red", crop_left=0.8, crop_width=0.9)
        fixed = preset.normalized()
        self.assertEqual((fixed.mode, fixed.zoom, fixed.background), ("blur", 3.0, "blur"))
        self.assertAlmostEqual(fixed.crop_width, 0.2)

    def test_smart_window_follows_motion(self):
        motion = np.ones(160)
        motion[130:140] = 20
        self.assertGreater(window_position(motion, 0.3), 0.7)
        self.assertEqual(window_position(np.zeros(160), 0.3), 0.5)


@unittest.skipUnless(FFMPEG and FFPROBE, "нужны FFmpeg и FFprobe")
class BannerTest(unittest.TestCase):
    """Главный клип красный с тоном, баннер зелёный: по кадрам видно порядок."""

    @classmethod
    def setUpClass(cls):
        folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        cls.folder = Path(folder.name)
        cls.main = cls.make("main.mp4", "red", 6, audio=True)
        cls.ad = cls.make("ad.mp4", "lime", 2, audio=True)
        cls.mute_ad = cls.make("mute.mp4", "lime", 2, audio=False)
        cls.mute_main = cls.make("mute_main.mp4", "red", 6, audio=False)

    @classmethod
    def make(cls, name, color, seconds, audio):
        path = cls.folder / name
        command = [FFMPEG, "-v", "error", "-f", "lavfi", "-i", f"color={color}:size=640x360:rate=30"]
        if audio:
            command += ["-f", "lavfi", "-i", "sine=frequency=440"]
        subprocess.run(command + ["-t", str(seconds), "-pix_fmt", "yuv420p", str(path)], check=True)
        return probe(FFPROBE, path)

    def center_color(self, path, time):
        data = subprocess.run(
            [FFMPEG, "-v", "error", "-ss", str(time), "-i", str(path), "-frames:v", "1",
             "-vf", "crop=20:20,scale=1:1", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
            capture_output=True, check=True,
        ).stdout
        return "ad" if data[1] > data[0] else "main"

    def loudness(self, path, start):
        data = subprocess.run(
            [FFMPEG, "-v", "error", "-ss", str(start), "-t", "0.5", "-i", str(path),
             "-ac", "1", "-f", "f32le", "-"], capture_output=True, check=True,
        ).stdout
        return float(np.abs(np.frombuffer(data, np.float32)).mean())

    def export(self, name, main, ad, **banner):
        output = self.folder / name
        export_clip(
            FFMPEG, FFPROBE, main, 0, 6, output, Preset(mode="crop"),
            banner=Banner(ad, width=1.0, height=1.0, **banner),
        )
        return output

    def test_banner_is_inserted_in_the_middle(self):
        output = self.export("with.mp4", self.main, self.ad)
        info = probe(FFPROBE, output)
        self.assertAlmostEqual(info.duration, 8.0, delta=0.15)
        # 0–3 с клип, 3–5 с баннер, 5–8 с продолжение клипа.
        colors = [self.center_color(output, t) for t in (1.0, 3.5, 4.8, 5.5, 7.5)]
        self.assertEqual(colors, ["main", "ad", "ad", "main", "main"])
        self.assertGreater(self.loudness(output, 3.5), 0.01)

    def test_silent_banner_and_silent_video(self):
        output = self.export("quiet.mp4", self.main, self.mute_ad)
        self.assertLess(self.loudness(output, 3.5), 0.005)
        self.assertGreater(self.loudness(output, 6.0), 0.01)
        output = self.export("ad_sound.mp4", self.mute_main, self.ad, moment=0.25)
        self.assertGreater(self.loudness(output, 2.0), 0.01)
        self.assertLess(self.loudness(output, 5.0), 0.005)

    def test_thumbnail_when_video_is_shorter_than_sound(self):
        path = self.folder / "short_video.mp4"
        subprocess.run(
            [FFMPEG, "-v", "error", "-f", "lavfi", "-i", "color=red:size=108x192:rate=30:duration=2",
             "-f", "lavfi", "-i", "sine=duration=10", "-pix_fmt", "yuv420p", str(path)], check=True)
        thumbnail = make_thumbnail(FFMPEG, path, 10, str(self.folder))
        self.assertTrue(thumbnail and Path(thumbnail).is_file())

    def test_thumbnail_and_preview_frames(self):
        thumbnail = make_thumbnail(FFMPEG, self.main.path, 6, str(self.folder))
        self.assertTrue(Path(thumbnail).is_file())
        data, width, height = grab_frame(FFMPEG, self.main, 1.0, 320)
        self.assertEqual((width, height, len(data)), (320, 180, 320 * 180 * 3))
        played = list(frames(FFMPEG, self.ad, 0, 2, 160, threading.Event()))
        self.assertAlmostEqual(len(played), 60, delta=2)
