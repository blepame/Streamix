"""Проверка на настоящем FFmpeg с синтетическим видео."""

import subprocess
import tempfile
import threading
import unittest
from pathlib import Path

from streamix.clips.presets import Preset
from streamix.clips.exporter import export_clip, free_name
from streamix.core.environment import find_tool
from streamix.media.probe import MediaError, probe
from streamix.media.runner import Cancelled

FFMPEG = find_tool("ffmpeg")
FFPROBE = find_tool("ffprobe")


@unittest.skipUnless(FFMPEG and FFPROBE, "нужны FFmpeg и FFprobe")
class ExportTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        cls.folder = Path(folder.name)
        # Имя с пробелами и кириллицей — частый случай на Windows.
        cls.source = cls.make("стрим с игрой.mp4", audio=True)
        cls.silent = cls.make("silent.mp4", audio=False)

    @classmethod
    def make(cls, name, audio):
        path = cls.folder / name
        command = [FFMPEG, "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=30"]
        if audio:
            command += ["-f", "lavfi", "-i", "sine=frequency=440"]
        subprocess.run(command + ["-t", "4", "-pix_fmt", "yuv420p", str(path)], check=True)
        return path

    def export(self, source, name, **options):
        output = self.folder / "out" / name
        info = probe(FFPROBE, source)
        export_clip(FFMPEG, FFPROBE, info, 1.0, 2.0, output, **options)
        return probe(FFPROBE, output)

    def test_all_modes_make_vertical_clips(self):
        for mode in ("blur", "crop", "game_cam", "smart"):
            result = self.export(self.source, f"{mode}.mp4", preset=Preset(mode=mode, x=0.2, zoom=1.3, crop_left=0.1, crop_width=0.8))
            self.assertEqual((result.width, result.height), (1080, 1920), mode)
            self.assertAlmostEqual(result.duration, 2.0, delta=0.15)
            self.assertTrue(result.has_audio)

    def test_software_encoder_and_no_audio(self):
        result = self.export(
            self.silent, "silent.mp4", preset=Preset(), encoder_setting="software"
        )
        self.assertFalse(result.has_audio)
        self.assertEqual(result.video_codec, "h264")

    def test_cancel_leaves_no_files(self):
        output = self.folder / "cancel" / "clip.mp4"
        cancel = threading.Event()
        with self.assertRaises(Cancelled):
            export_clip(
                FFMPEG, FFPROBE, probe(FFPROBE, self.source), 0, 4, output, Preset(),
                "software", cancel, lambda _: cancel.set(),
            )
        self.assertEqual(list(output.parent.iterdir()), [])

    def test_existing_file_is_not_overwritten(self):
        output = self.folder / "keep.mp4"
        output.write_bytes(b"keep")
        with self.assertRaises(MediaError):
            export_clip(
                FFMPEG, FFPROBE, probe(FFPROBE, self.source), 0, 2, output, Preset()
            )
        self.assertEqual(output.read_bytes(), b"keep")
        self.assertEqual(free_name(self.folder, "x").name, "x_001.mp4")

    def test_errors_are_reported(self):
        broken = self.folder / "broken.mp4"
        broken.write_bytes(b"not a video")
        with self.assertRaises(MediaError):
            probe(FFPROBE, broken)
        with self.assertRaises(MediaError):
            export_clip(
                FFMPEG, FFPROBE, probe(FFPROBE, self.source), 99, 2,
                self.folder / "late.mp4", Preset(),
            )
