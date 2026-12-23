"""Новый редактор: модель монтажа, паузы, перенос слоёв мышью, экспорт кусками и само окно."""

import json
import os
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from streamix.analysis import silence
from streamix.clips import timeline
from streamix.clips.exporter import export_clip
from streamix.clips.presets import BUILTIN, Preset, PresetManager
from streamix.core.database import Database, NewClip
from streamix.core.environment import find_tool
from streamix.core.settings import SettingsManager
from streamix.media.probe import probe
from streamix.ui import studio_drag
from streamix.ui.compose import HEIGHT, WIDTH
from streamix.ui.studio import StudioEditor

FFMPEG, FFPROBE = find_tool("ffmpeg", ""), find_tool("ffprobe", "")


class TimelineTests(unittest.TestCase):
    def test_split_delete_and_times(self):
        segments = timeline.split(((10.0, 20.0),), 4.0)
        self.assertEqual(segments, ((10.0, 14.0), (14.0, 20.0)))
        self.assertEqual(timeline.split(segments, 4.0), segments)  # по краю не режется
        segments = timeline.delete(segments, 0)
        self.assertEqual(segments, ((14.0, 20.0),))
        self.assertEqual(timeline.delete(segments, 0), segments)  # весь клип не удалить
        pieces = ((0.0, 2.0), (5.0, 8.0))
        self.assertEqual(timeline.source_time(pieces, 3.0), (1, 6.0))
        self.assertEqual(timeline.clip_time(pieces, 6.0), 3.0)
        self.assertEqual(timeline.clip_time(pieces, 3.0), 2.0)

    def test_edges_stop_at_neighbours_and_file(self):
        pieces = ((5.0, 8.0), (10.0, 12.0))
        self.assertEqual(timeline.move_edge(pieces, 0, False, 30, 0, 20)[0], (5.0, 10.0))
        self.assertEqual(timeline.move_edge(pieces, 1, True, 0, 0, 20)[1], (8.0, 12.0))
        self.assertEqual(timeline.move_edge(pieces, 0, True, -5, 0, 20)[0], (0.0, 8.0))
        self.assertEqual(timeline.move_edge(pieces, 1, False, 99, 0, 20)[1], (10.0, 20.0))

    def test_silence_cut_is_returned(self):
        pieces = ((0.0, 10.0), (10.0, 20.0))
        kept, removed = timeline.subtract(pieces, [(3.0, 6.0), (18.0, 30.0)])
        self.assertEqual(kept, ((0.0, 3.0), (6.0, 10.0), (10.0, 18.0)))
        self.assertEqual(removed, ((3.0, 6.0), (18.0, 20.0)))
        # вырезанное склеивается обратно, ручной разрез на 10-й секунде остаётся
        self.assertEqual(timeline.restore(kept, removed), pieces)

    def test_history(self):
        history = timeline.History("a")
        self.assertFalse(history.do("a"))
        history.do("b")
        history.do("c")
        history.undo()
        self.assertEqual(history.state, "b")
        history.redo()
        self.assertEqual(history.state, "c")
        history.undo()
        history.do("d")
        self.assertFalse(history.can_redo)

    def test_project_is_dropped_when_the_clip_changed(self):
        with tempfile.TemporaryDirectory() as folder:
            path = timeline.project_path(Path(folder), 7)
            timeline.save_project(path, {"source": "a.mp4", "base": [1.0, 5.0]})
            self.assertIsNotNone(timeline.load_project(path, "a.mp4", (1.0, 5.0)))
            self.assertIsNone(timeline.load_project(path, "a.mp4", (1.0, 7.0)))
            self.assertIsNone(timeline.load_project(path, "b.mp4", (1.0, 5.0)))

    def test_silences_keep_a_margin(self):
        heard = [True, False, False, False, False, True, False]
        self.assertEqual(silence.silences(heard, 100.0, 1.5), [(100.75, 102.25)])


class DragTests(unittest.TestCase):
    def test_picture_follows_the_mouse(self):
        preset = Preset(mode="crop")
        moved = studio_drag.drag(preset, "video", 100, 0, (1920, 1080))
        self.assertLess(moved.x, preset.x)  # тянем вправо — видна левая часть
        self.assertEqual(moved.y, preset.y)  # по вертикали запаса нет

    def test_camera_area_divider_and_wheel(self):
        preset = Preset(mode="game_cam")
        self.assertEqual(studio_drag.hit(preset, 100, 100), "camera")
        self.assertEqual(studio_drag.hit(preset, 100, HEIGHT * preset.cam_share), "divider")
        self.assertEqual(studio_drag.hit(preset, 100, HEIGHT - 5), "video")
        self.assertGreater(
            studio_drag.drag(preset, "divider", 0, 96, (1920, 1080)).cam_share, preset.cam_share)
        self.assertLess(
            studio_drag.drag(preset, "camera", 0, 50, (1920, 1080)).cam_top, preset.cam_top)
        self.assertLess(studio_drag.zoom(preset, "camera", 2).cam_width, preset.cam_width)
        self.assertGreater(studio_drag.zoom(preset, "video", 2).zoom, preset.zoom)
        self.assertEqual(
            studio_drag.hit(Preset(title="x"), WIDTH / 2, HEIGHT * Preset().title_y), "title")


@unittest.skipUnless(FFMPEG and FFPROBE, "нет FFmpeg")
class StudioTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.folder = Path(tempfile.mkdtemp())
        cls.source = cls.folder / "source.mp4"
        subprocess.run(
            [FFMPEG, "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc=s=640x360:r=30:d=20",
             "-f", "lavfi", "-i", "sine=f=440:d=20", "-c:v", "libx264", "-g", "30",
             "-c:a", "aac", "-shortest", str(cls.source)], check=True)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.folder, ignore_errors=True)

    def durations(self, path: Path) -> list[float]:
        out = subprocess.run(
            [FFPROBE, "-v", "error", "-show_entries", "stream=duration", "-of", "json", str(path)],
            capture_output=True, check=True).stdout
        return [float(s["duration"]) for s in json.loads(out)["streams"]]

    def test_export_of_pieces_keeps_sound_and_picture_together(self):
        info = probe(FFPROBE, self.source)
        pieces = ((2.0, 4.0), (6.0, 7.5), (10.0, 13.0))
        for preset in BUILTIN[:3]:
            target = self.folder / f"{preset.mode}.mp4"
            export_clip(FFMPEG, FFPROBE, info, 0, 0, target, preset, "software", segments=pieces)
            for duration in self.durations(target):
                self.assertAlmostEqual(duration, 6.5, delta=0.1)

    def wait(self, condition, seconds=60):
        end = time.monotonic() + seconds
        while not condition() and time.monotonic() < end:
            self.app.processEvents()
            time.sleep(0.02)
        self.assertTrue(condition())

    def test_window_edits_saves_and_reopens(self):
        data = Path(tempfile.mkdtemp(dir=self.folder))
        clip_file = data / "clip.mp4"
        shutil.copy(self.source, clip_file)
        database = Database(data / "library.db")
        self.addCleanup(database.close)
        settings = SettingsManager(data / "settings.json")
        clip_id = database.add_clip(NewClip(
            "s", "clip", str(clip_file), "2026-12-01", 10.0, 100, 50, 6.0, 8.0,
            source_path=str(self.source), source_start=5.0, source_duration=10.0))
        presets = PresetManager(data / "presets.json")

        editor = StudioEditor(settings, database, presets, clip_id)
        editor.present()
        self.assertTrue(editor.isMaximized())  # в первый раз — на весь экран
        editor.showNormal()
        editor.setGeometry(40, 50, 1400, 900)
        self.wait(lambda: editor.timeline.thumbs and editor.preview.source is not None)
        editor.timeline.set_playhead(4.0)
        editor.split()
        editor.timeline.current = 0
        editor.delete()
        self.assertEqual(editor.segments, ((9.0, 15.0),))
        editor.undo()
        self.assertEqual(editor.segments, ((5.0, 9.0), (9.0, 15.0)))
        editor.redo()
        editor.move_edge(0, False, 13.0)

        editor.timeline.set_playhead(0.0)
        editor.preview.seek(0.0)
        editor.preview.warm_now()  # заранее запущенное чтение достаётся проигрыванию
        warm = editor.preview.player._warm
        editor.preview.toggle()
        self.assertIs(editor.preview.player.cancel, warm.cancel)
        self.wait(lambda: editor.timeline.playhead > 0.5, 30)
        editor.preview.toggle()  # пауза держит место, продолжение идёт с него же
        self.assertFalse(editor.preview.playing)
        held = editor.preview.playhead
        end = time.monotonic() + 0.4
        while time.monotonic() < end:
            self.app.processEvents()
        self.assertLess(editor.preview.playhead - held, 0.3)
        editor.preview.toggle()
        self.assertTrue(editor.preview.playing)
        self.wait(lambda: not editor.preview.playing, 30)
        self.assertGreater(editor.timeline.playhead, 3.0)

        editor.save(replace_original=True)
        self.wait(lambda: not editor.rendering)
        self.assertIn("Готово", editor.status.text())
        self.assertAlmostEqual(database.get_clip(clip_id)["duration"], 4.0, delta=0.2)
        editor.close()
        self.wait(lambda: not editor.reading)

        again = StudioEditor(settings, database, presets, clip_id)
        again.present()
        self.assertFalse(again.isMaximized())  # открылось так, как закрыли
        self.assertEqual(again.segments, ((9.0, 13.0),))  # монтаж на месте
        again.close()
        self.wait(lambda: not again.reading)


if __name__ == "__main__":
    unittest.main()
