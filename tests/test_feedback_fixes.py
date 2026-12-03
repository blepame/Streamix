"""Исправления по отзывам: общие ссылки, смена пресета на ходу, перемотка щелчком."""

import importlib.util
import os
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path

from streamix.clips.presets import Preset
from streamix.core.database import Database
from streamix.core.environment import find_tool
from streamix.core.settings import Settings, SettingsManager
from streamix.pipeline import Look

HAS_QT = importlib.util.find_spec("PySide6") is not None
FFMPEG = find_tool("ffmpeg")
FFPROBE = find_tool("ffprobe")


@unittest.skipUnless(FFMPEG and FFPROBE, "нужны FFmpeg и FFprobe")
class LookTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def test_changes_are_seen_by_the_next_clip(self):
        advert = self.folder / "ad.mp4"
        subprocess.run([FFMPEG, "-v", "error", "-f", "lavfi", "-i", "color=size=320x180:rate=30",
                        "-t", "1", "-pix_fmt", "yuv420p", str(advert)], check=True)
        chosen = [Preset("a", "blur"), Settings()]
        look = Look(chosen[0], chosen[1], FFPROBE, lambda: tuple(chosen))
        self.assertEqual(look.current(), (chosen[0], None, ""))
        chosen[0] = Preset("b", "crop")
        chosen[1] = Settings(banner_enabled=True, banner_path=str(advert))
        preset, banner, _ = look.current()
        self.assertEqual((preset.name, banner.info.path), ("b", advert))
        self.assertIs(look.current()[1], banner)  # файл не перечитывается без изменений

    def test_threshold_changed_during_analysis_is_used(self):
        from streamix.live import LiveSession

        settings = Settings(interest_threshold=40, library_root=str(self.folder))
        now = [settings]
        session = LiveSession(
            FFMPEG, FFPROBE, "sky", settings, Preset(), self.folder / "db.sqlite",
            threading.Event(), lambda _: None, lambda _: None,
            look_source=lambda: (Preset(), now[0]),
        )
        database = Database(self.folder / "db.sqlite")
        self.addCleanup(database.close)
        now[0] = Settings(interest_threshold=70, scoring_mode="new", library_root="другая")
        session._refresh_settings(database)
        self.assertEqual(session.settings.interest_threshold, 70)
        self.assertEqual(session.history.mode, "new")
        self.assertEqual(session.settings.library_root, str(self.folder))

    def test_live_clip_uses_preset_chosen_during_the_stream(self):
        from streamix.detection.events import manual_event
        from streamix.live import LiveSession
        from streamix.media.probe import probe
        from streamix.sources.recorder import Segment

        source = self.folder / "seg.ts"
        subprocess.run([FFMPEG, "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=10",
                        "-t", "20", "-pix_fmt", "yuv420p", "-c:v", "libx264", "-f", "mpegts",
                        str(source)], check=True)
        settings = Settings(library_root=str(self.folder / "library"))
        chosen = [Preset("Старый", "blur")]
        session = LiveSession(
            FFMPEG, FFPROBE, "sky", settings, chosen[0], self.folder / "db.sqlite",
            threading.Event(), lambda _: None, lambda _: None,
            look_source=lambda: (chosen[0], settings),
        )
        database = Database(self.folder / "db.sqlite")
        self.addCleanup(database.close)
        segments = [Segment(source, 0.0, probe(FFPROBE, source).duration)]
        event = manual_event({"laugh": [0.0] * 40}, 0, 39)
        chosen[0] = Preset("Новый", "crop")  # пользователь сменил пресет после запуска
        session._render(event, 2.0, 8.0, segments, database)
        (clip,) = database.existing_clips()
        self.assertEqual(clip["preset_name"], "Новый", session.report.message)
        self.assertIn('"crop"', clip["preset_json"])


@unittest.skipUnless(HAS_QT, "PySide6 не установлен")
class InterfaceTest(unittest.TestCase):
    def setUp(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        self.app = QApplication.instance() or QApplication([])
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def window(self):
        from streamix.ui.main_window import MainWindow

        database = Database(self.folder / "library.db")
        self.addCleanup(database.close)
        window = MainWindow(SettingsManager(self.folder / "settings.json"), database)
        self.addCleanup(window.close)
        return window

    def test_tab_names(self):
        window = self.window()
        self.assertEqual(
            [window.navigation.item(i).text() for i in range(window.navigation.count())],
            ["Доска", "Анализируй", "Список клипов", "Пресеты", "Налаштунки"],
        )

    def test_links_are_the_same_on_both_pages(self):
        window = self.window()
        board, analysis = window.dashboard.streams, window.analysis.live.streams
        analysis.rows[0].edit.setText("twitch.tv/first")
        self.assertEqual(board.urls(), ["twitch.tv/first"])
        self.assertTrue(window.dashboard.start_button.isEnabled())
        analysis.add_button.click()
        analysis.rows[1].edit.setText("twitch.tv/second")
        self.assertEqual(board.urls(), ["twitch.tv/first", "twitch.tv/second"])
        board.rows[0].remove_button.click()
        self.assertEqual(analysis.urls(), ["twitch.tv/second"])
        board.rows[0].edit.setText("twitch.tv/third")
        self.assertEqual(analysis.urls(), ["twitch.tv/third"])
        # Идёт анализ файла: поля трансляций заблокированы, но список всё равно повторяется.
        window.analysis._task = object()
        window.analysis._update_buttons()
        board.add_button.click()
        board.rows[1].remove_button.click()
        self.assertEqual(analysis.urls(), ["twitch.tv/third"])
        window.analysis._task = None

    def test_links_are_kept_only_when_enabled(self):
        window = self.window()
        window.dashboard.streams.rows[0].edit.setText("twitch.tv/first")
        window.close()
        self.assertEqual(window.settings.current.saved_links, "")  # по умолчанию выключено

        window = self.window()
        self.assertFalse(window.settings_page.save_links.isChecked())
        window.settings_page.save_links.setChecked(True)
        window.analysis.live.streams.rows[0].edit.setText("twitch.tv/first")
        window.analysis.live.streams.add_row("twitch.tv/second")
        window.close()

        window = self.window()
        expected = ["twitch.tv/first", "twitch.tv/second"]
        self.assertEqual(window.dashboard.streams.urls(), expected)
        self.assertEqual(window.analysis.live.streams.urls(), expected)
        self.assertTrue(window.dashboard.start_button.isEnabled())
        window.settings_page.save_links.setChecked(False)
        window.close()
        self.assertEqual(window.settings.current.saved_links, "")

    def test_preset_can_be_changed_while_live(self):
        window = self.window()
        window.analysis._task = object()
        window.analysis._update_buttons()
        self.assertTrue(window.analysis.preset_box.isEnabled())
        window.presets_page.names.setCurrentText("Умное кадрирование")
        self.assertEqual(window.analysis._current_look()[0].name, "Умное кадрирование")
        window.analysis.refresh()
        self.assertEqual(window.analysis.preset_box.currentText(), "Умное кадрирование")
        window.analysis._task = None

    def test_click_on_video_slider_jumps_there(self):
        from PySide6.QtCore import QPoint, Qt
        from PySide6.QtTest import QTest

        from streamix.ui.preview import SeekSlider
        from streamix.ui.theme import apply_theme

        apply_theme(self.app)
        slider = SeekSlider(Qt.Orientation.Horizontal)
        slider.setRange(0, 1000)
        slider.resize(400, 24)
        slider.show()
        self.addCleanup(slider.close)
        released = []
        slider.sliderReleased.connect(lambda: released.append(slider.value()))
        for x, expected in ((300, 750), (100, 250), (399, 1000), (1, 0)):
            QTest.mouseClick(slider, Qt.MouseButton.LeftButton, pos=QPoint(x, 12))
            self.assertAlmostEqual(slider.value(), expected, delta=30)
        self.assertEqual(len(released), 4)  # после щелчка предпросмотр перематывается


if __name__ == "__main__":
    unittest.main()
