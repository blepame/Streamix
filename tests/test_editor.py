import importlib.util
import os
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path

from streamix.clips.presets import Preset, PresetManager
from streamix.core.database import Database
from streamix.core.environment import find_tool
from streamix.core.settings import Settings, SettingsManager
from streamix.media.probe import probe
from streamix.pipeline import process_video

FFMPEG = find_tool("ffmpeg")
FFPROBE = find_tool("ffprobe")
HAS_QT = importlib.util.find_spec("PySide6") is not None


@unittest.skipUnless(HAS_QT and FFMPEG and FFPROBE, "нужны PySide6 и FFmpeg")
class EditorTest(unittest.TestCase):
    def setUp(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        self.app = QApplication.instance() or QApplication([])
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.source = self.folder / "20261201_stream.mp4"
        subprocess.run([
            FFMPEG, "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=30",
            "-f", "lavfi", "-i",
            "aevalsrc=sin(2*PI*800*t)*if(between(t\\,30\\,34)\\,0.8\\,0.03):s=16000",
            "-t", "60", "-pix_fmt", "yuv420p", str(self.source),
        ], check=True)
        self.settings = SettingsManager(self.folder / "settings.json")
        self.settings.update(library_root=str(self.folder / "library"), preview_volume=0,
                             require_evidence=False)
        self.database = Database(self.folder / "db.sqlite")
        self.addCleanup(self.database.close)
        saved = []
        process_video(
            FFMPEG, FFPROBE, probe(FFPROBE, self.source), self.settings.current, "Sky", Preset(),
            self.folder / "db.sqlite", threading.Event(), lambda *_: None, saved.append,
        )
        self.clip_id, self.path = saved[0].clip_id, saved[0].path

    def wait(self, condition):
        started = time.time()
        while not condition():
            self.assertLess(time.time() - started, 60)
            self.app.processEvents()
            time.sleep(0.01)

    def editor(self):
        from streamix.ui.editor import ClipEditor, unavailable_reason

        self.assertEqual(unavailable_reason(self.database.get_clip(self.clip_id)), "")
        editor = ClipEditor(
            self.settings, self.database, PresetManager(self.folder / "presets.json"), self.clip_id
        )
        self.wait(lambda: editor.preview.source is not None and not editor.preview.busy)
        return editor

    def test_edit_replaces_only_this_clip_and_keeps_rating(self):
        self.database.set_feedback(self.clip_id, False, ("silent",))
        before = self.path.read_bytes()
        editor = self.editor()
        editor.controls.mode.setCurrentIndex(editor.controls.mode.findData("game_cam"))
        editor.controls._camera_selected(0.5, 0.5, 0.4, 0.4)
        editor.controls.sliders["zoom"].setValue(150)
        editor.save(replace_original=True)
        self.wait(lambda: editor._task is None)
        self.assertTrue(editor.status.text().startswith("Готово"), editor.status.text())
        self.assertNotEqual(self.path.read_bytes(), before)
        result = probe(FFPROBE, self.path)
        self.assertEqual((result.width, result.height), (1080, 1920))
        self.assertEqual(self.database.feedback(self.clip_id), (False, ("silent",)))
        self.assertEqual(list(self.path.parent.glob("*.edit-*")), [])
        editor.reject()

        again = self.editor()  # прошлые значения запоминаются
        self.assertEqual((again.controls.preset.mode, again.controls.preset.zoom), ("game_cam", 1.5))
        again.save(replace_original=False)
        self.wait(lambda: again._task is None)
        self.assertEqual(again.result_path.name, f"{self.path.stem}_edit1.mp4")
        self.assertEqual(len(self.database.existing_clips()), 2)
        again.reject()

    def test_trim_changes_length_and_is_remembered(self):
        before = self.database.get_clip(self.clip_id)
        editor = self.editor()
        editor.start_shift.setValue(-3)
        editor.end_shift.setValue(4)
        editor.save(replace_original=True)
        self.wait(lambda: editor._task is None)
        after = self.database.get_clip(self.clip_id)
        self.assertAlmostEqual(after["source_start"], before["source_start"] - 3, delta=0.05)
        self.assertAlmostEqual(after["source_duration"], before["source_duration"] + 7, delta=0.05)
        self.assertAlmostEqual(probe(FFPROBE, self.path).duration, after["source_duration"],
                               delta=0.2)
        self.assertEqual(editor.start_shift.value(), 0)
        self.wait(lambda: not editor.preview.busy)
        editor.reject()

    def test_missing_source_is_explained(self):
        from streamix.ui.editor import unavailable_reason

        self.source.unlink()
        self.assertIn("не найден", unavailable_reason(self.database.get_clip(self.clip_id)))

    def test_ratings_are_synchronised_between_pages(self):
        from streamix.pipeline import SavedClip
        from streamix.detection.events import Clip, Event
        from streamix.ui.main_window import MainWindow

        window = MainWindow(self.settings, self.database)
        self.addCleanup(window.close)
        window.show()
        window.analysis._add_row(
            SavedClip(Clip(0, 15, Event(1, 2, 1, 80, ())), self.path, self.clip_id)
        )
        self.database.set_feedback(self.clip_id, False)  # отмечено в Lists
        window.navigation.setCurrentRow(1)
        self.assertIn("✓", window.analysis.table.cellWidget(0, 4).no.text())
        window.navigation.setCurrentRow(2)
        library = window.stack.currentWidget().widget()
        library.table.cellWidget(0, 4).yes.click()
        window.navigation.setCurrentRow(1)
        self.assertIn("✓", window.analysis.table.cellWidget(0, 4).yes.text())
        self.assertNotIn("✓", window.analysis.table.cellWidget(0, 4).no.text())
        from PySide6.QtCore import QThreadPool

        QThreadPool.globalInstance().waitForDone()
