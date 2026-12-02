import importlib.util
import os
import tempfile
import unittest
from pathlib import Path

from streamix.core.environment import find_tool, ffmpeg_problem, folder_problem
from streamix.core.settings import SettingsManager

HAS_QT = importlib.util.find_spec("PySide6") is not None
FFMPEG = find_tool("ffmpeg")


class FFmpegProblemTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def test_missing_and_broken(self):
        self.assertIn("нет файлов ffmpeg.exe и ffprobe.exe", folder_problem(str(self.folder)))
        for name in ("ffmpeg.exe", "ffprobe.exe"):
            (self.folder / name).write_bytes(b"not a program")
        self.assertIn("не запускается", folder_problem(str(self.folder)))

    @unittest.skipUnless(FFMPEG, "нужен FFmpeg")
    def test_working_ffmpeg(self):
        self.assertEqual(ffmpeg_problem(""), "")
        self.assertEqual(folder_problem(str(Path(FFMPEG).parent)), "")


@unittest.skipUnless(HAS_QT, "PySide6 не установлен")
class StartupGuideTest(unittest.TestCase):
    def setUp(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        self.app = QApplication.instance() or QApplication([])
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def guide(self, answers, folders):
        from PySide6.QtCore import QThreadPool

        from streamix.core.database import Database
        from streamix.ui.main_window import MainWindow
        from streamix.ui.startup import StartupGuide

        self.settings = SettingsManager(self.folder / "settings.json")
        database = Database(self.folder / "db.sqlite")
        window = MainWindow(self.settings, database)
        self.asked = []

        def close():
            window.close()
            QThreadPool.globalInstance().waitForDone()
            self.app.processEvents()
            database.close()

        self.addCleanup(close)
        guide = StartupGuide(window, self.settings)
        guide.ask = lambda title, text, action: (self.asked.append((title, text)), answers.pop(0))[1]
        guide.pick_folder = lambda title: folders.pop(0)
        self.window = window
        return guide

    def test_folder_is_asked_until_chosen_and_kept_after_close(self):
        target = str(self.folder / "clips")
        guide = self.guide([True, True], ["", target])
        guide.ensure_library_folder()
        self.assertEqual(len(self.asked), 2)
        self.assertEqual(self.settings.current.library_root, target)
        self.assertTrue((self.folder / "clips" / "Lists").is_dir())
        self.window.close()  # страница настроек не должна затереть выбор
        self.assertEqual(SettingsManager(self.settings.path).current.library_root, target)

    def test_later_closes_and_chosen_folder_is_not_asked_again(self):
        guide = self.guide([False], [])
        guide.ensure_library_folder()
        self.assertEqual((len(self.asked), self.settings.current.library_root), (1, ""))
        self.settings.update(library_root=str(self.folder))
        guide.ensure_library_folder()
        self.assertEqual(len(self.asked), 1)

    def test_no_ffmpeg_warning_when_it_works(self):
        guide = self.guide([], [])
        guide.report_ffmpeg("")
        self.assertEqual(self.asked, [])

    @unittest.skipUnless(FFMPEG, "нужен FFmpeg")
    def test_wrong_folder_is_rejected_then_good_one_saved(self):
        good = str(Path(FFMPEG).parent)
        guide = self.guide([True, True], [str(self.folder), good])
        guide.report_ffmpeg("FFmpeg не найден.")
        self.assertEqual(len(self.asked), 2)
        self.assertIn("нет файлов", self.asked[1][1])
        self.assertEqual(self.settings.current.ffmpeg_dir, str(Path(good)))
