import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from streamix.clips.presets import Preset, PresetManager, bindings, streamer_key
from streamix.core.settings import SettingsManager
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

    def test_camera_without_video(self):
        controls = FrameControls()
        self.assertFalse(controls.source.pixmap().isNull())
        controls.set_preset(Preset("x", "game_cam"))
        controls.source.selected.emit(0.5, 0.1, 0.2, 0.3)
        self.assertEqual((controls.preset.cam_left, controls.preset.cam_height), (0.5, 0.3))
        self.assertEqual(controls.source._region, (0.5, 0.1, 0.2, 0.3))


if __name__ == "__main__":
    unittest.main()
