import os
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication

from streamix.clips.frames import KEEP, frames, save_frame, streamers
from streamix.clips.presets import Preset, PresetManager, bindings, streamer_key
from streamix.core.environment import find_tool
from streamix.core.settings import Settings, SettingsManager
from streamix.live import LiveSession
from streamix.sources.recorder import Segment
from streamix.ui.frame_controls import FrameControls
from streamix.ui.pages.presets import PresetsPage


class StreamerPresetsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.settings = SettingsManager(self.folder / "settings.json")
        self.manager = PresetManager(self.folder / "presets.json")

    def test_pick(self):
        self.manager.save(Preset("Камера слева", "game_cam"))
        self.settings.update(streamer_presets='{"sasavot": "Камера слева"}')
        self.assertEqual(self.manager.pick(self.settings.current, "sasavot").name, "Размытый фон")
        self.settings.update(per_streamer_preset=True)
        self.assertEqual(self.manager.pick(self.settings.current, "SasaVot").name, "Камера слева")
        self.assertEqual(self.manager.pick(self.settings.current, "other").name, "Размытый фон")
        self.settings.update(preset="Вертикальное кадрирование", streamer_presets="не JSON")
        self.assertEqual(self.manager.pick(self.settings.current, "sasavot").name,
                         "Вертикальное кадрирование")
        self.assertEqual(streamer_key("https://www.twitch.tv/SasaVot"), "sasavot")

    def test_page_binds_and_removes(self):
        page = PresetsPage(self.settings, self.manager)
        self.addCleanup(page.shutdown)
        self.assertFalse(self.settings.current.per_streamer_preset)
        self.assertTrue(page.create("Под sasavot"))
        page.names.setCurrentText("Размытый фон")
        page.nick.setText("twitch.tv/Sasavot")
        page.bound_preset.setCurrentText("Под sasavot")
        page.bind()
        self.assertEqual(bindings(self.settings.current), {"sasavot": "Под sasavot"})
        self.assertTrue(self.settings.current.per_streamer_preset)
        page.names.setCurrentText("Под sasavot")  # настройка пресета не меняет общий
        self.assertEqual(self.settings.current.preset, "Размытый фон")
        page.per_streamer.setChecked(False)
        self.assertEqual(page.names.currentText(), self.settings.current.preset)
        page.per_streamer.setChecked(True)
        page.names.setCurrentText("Под sasavot")
        page._remove()
        self.assertEqual(bindings(self.settings.current), {})
        self.assertEqual(page.bound_list.count(), 0)

    def put_frame(self, nick, number):
        folder = self.folder / "frames" / nick
        folder.mkdir(parents=True, exist_ok=True)
        image = QImage(960, 540, QImage.Format.Format_RGB32)
        image.fill(0x123456 + number)
        self.assertTrue(image.save(str(folder / f"{number}.jpg")))

    def test_streamer_frame_and_own_camera(self):
        self.put_frame("sasavot", 1)
        self.put_frame("sasavot", 2)
        self.manager.save(Preset("Камера", "game_cam"))
        page = PresetsPage(self.settings, self.manager)
        self.addCleanup(page.shutdown)
        general = self.settings.current.preset
        page.who.setCurrentIndex(page.who.findData("sasavot"))
        self.assertIn("1 из 2", page.preview.message.text())
        self.assertIsNotNone(page.preview.source)
        page._next_frame()
        self.assertIn("2 из 2", page.preview.message.text())
        self.assertEqual(bindings(self.settings.current), {})  # выбор стримера ничего не меняет

        page.names.setCurrentText("Игра и веб-камера")  # выбор пресета назначает его
        self.assertEqual(bindings(self.settings.current), {"sasavot": "Игра и веб-камера"})
        self.assertTrue(self.settings.current.per_streamer_preset)
        page.controls.source.selected.emit(0.5, 0.1, 0.2, 0.3)
        page._save()  # встроенный пресет общий: камера уходит в личный
        self.assertEqual(bindings(self.settings.current), {"sasavot": "sasavot"})
        self.assertEqual(self.manager.get("sasavot").cam_left, 0.5)
        self.assertEqual(self.manager.get("Игра и веб-камера").cam_left, 0.0)
        self.assertEqual(page.names.currentText(), "sasavot")
        self.assertEqual(self.settings.current.preset, general)

        page.who.setCurrentIndex(0)
        self.assertIsNone(page.preview.source)
        self.assertEqual(page.names.currentText(), general)
        page.who.setCurrentIndex(page.who.findData("sasavot"))
        self.assertEqual(page.names.currentText(), "sasavot")

    @unittest.skipUnless(find_tool("ffmpeg", ""), "нужен FFmpeg")
    def test_frames_are_saved_and_limited(self):
        video = self.folder / "a.ts"
        subprocess.run([find_tool("ffmpeg", ""), "-v", "error", "-f", "lavfi", "-i",
                        "color=size=1280x720:rate=5", "-t", "1", str(video)], check=True)
        for _ in range(KEEP + 2):
            save_frame(find_tool("ffmpeg", ""), video, self.folder, "SasaVot")
        saved = frames(self.folder, "sasavot")
        self.assertEqual(len(saved), KEEP)
        self.assertEqual(QImage(str(saved[0])).width(), 960)
        self.assertEqual(streamers(self.folder), ["sasavot"])

    def test_live_frame_schedule(self):
        session = LiveSession(
            "x", "x", "chan", Settings(library_root=str(self.folder)), Preset(),
            self.folder / "a.db", threading.Event(), lambda s: None, lambda c: None,
        )
        video = self.folder / "seg.ts"
        video.write_bytes(b"x")
        with mock.patch("streamix.live.save_frame") as save:
            for analyzed in range(10, 4000, 10):
                session._remember_frame(Segment(video, analyzed - 10, analyzed), analyzed)
        self.assertEqual(save.call_count, 4)  # 10, 310, 2110 и 3910 секунды

    def test_camera_without_video(self):
        controls = FrameControls()
        self.assertFalse(controls.source.pixmap().isNull())
        controls.set_preset(Preset("x", "game_cam"))
        controls.source.selected.emit(0.5, 0.1, 0.2, 0.3)
        self.assertEqual((controls.preset.cam_left, controls.preset.cam_height), (0.5, 0.3))
        self.assertEqual(controls.source._region, (0.5, 0.1, 0.2, 0.3))


if __name__ == "__main__":
    unittest.main()
