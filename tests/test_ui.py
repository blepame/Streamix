import importlib.util
import os
import tempfile
import time
import unittest
from pathlib import Path

HAS_QT = importlib.util.find_spec("PySide6") is not None


@unittest.skipUnless(HAS_QT, "PySide6 не установлен")
class MainWindowTest(unittest.TestCase):
    def test_navigation_and_settings(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtCore import QThreadPool
        from PySide6.QtWidgets import QApplication

        from streamix.core.database import Database, NewClip
        from streamix.ui.feedback import ReasonsDialog
        from streamix.core.settings import SettingsManager
        from streamix.ui.main_window import MainWindow

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            settings = SettingsManager(root / "settings.json")
            database = Database(root / "library.db")
            window = MainWindow(settings, database)
            window.show()
            for row in range(window.navigation.count()):
                window.navigation.setCurrentRow(row)
                app.processEvents()
                self.assertEqual(window.stack.currentIndex(), row)

            page = window.settings_page
            page.library_edit.setText(str(root / "clips"))
            page.numbers["interest_threshold"].setValue(65)
            page.save()
            self.assertTrue((root / "clips" / "Lists").is_dir())
            self.assertEqual(SettingsManager(settings.path).current.interest_threshold, 65)

            (root / "a.mp4").write_bytes(b"x")  # список показывает только существующие файлы
            clip_id = database.add_clip(NewClip(
                streamer="Sky", title="Sky_001", file_path=str(root / "a.mp4"),
                stream_date="2026-12-01",
                duration=20, size_bytes=1, score=90, event_start=1, event_end=2,
            ))
            window.navigation.setCurrentRow(2)
            library = window.stack.currentWidget().widget()
            rating = library.table.cellWidget(0, 4)
            rating.yes.click()
            self.assertEqual(database.feedback(clip_id), (True, ()))
            self.assertIn("✓", rating.yes.text())
            self.assertIn("клипов 1", library.stats.text())
            library.search.setText("нет такого")
            self.assertEqual(library.table.rowCount(), 0)
            library.search.setText("sky_001")
            self.assertEqual(library.table.rowCount(), 1)
            library.table.selectRow(0)
            library.rename_to(clip_id, root / "a.mp4", "Лучший момент")
            self.assertTrue((root / "Лучший момент.mp4").exists())
            library.search.setText("")
            self.assertTrue(library.table.item(0, 0).text().startswith("Лучший момент"))
            # Новый клип появляется в открытом списке сам, выбранная строка остаётся.
            library.table.selectRow(0)
            (root / "new.mp4").write_bytes(b"x")
            database.add_clip(NewClip(
                streamer="Sky", title="Новый", file_path=str(root / "new.mp4"),
                stream_date="2026-12-02", duration=20, size_bytes=1, score=50,
                event_start=1, event_end=2,
            ))
            window.analysis.clip_added.emit()
            started = time.time()
            while library.table.rowCount() != 2:
                self.assertLess(time.time() - started, 5)
                app.processEvents()
                time.sleep(0.02)
            selected = library.table.item(library.table.currentRow(), 0).text()
            self.assertTrue(selected.startswith("Лучший момент"), selected)

            dialog = ReasonsDialog(("silent",), window)
            dialog.boxes["too_short"].setChecked(True)
            self.assertEqual(dialog.reasons(), ("silent", "too_short"))

            # Настройки сохраняются сами, без кнопки.
            page.numbers["interest_threshold"].setValue(55)
            page.require_evidence.setChecked(False)
            started = time.time()
            while SettingsManager(settings.path).current.interest_threshold != 55:
                self.assertLess(time.time() - started, 5)
                app.processEvents()
                time.sleep(0.02)
            self.assertFalse(SettingsManager(settings.path).current.require_evidence)
            page.ffmpeg_edit.setText(str(root))
            page.save()
            self.assertIn("нет ffmpeg", page.status.text())
            page.ffmpeg_edit.setText("")
            page.save()
            page.numbers["pre_roll_seconds"].setValue(9)  # окно закроют раньше таймера

            presets = window.presets_page
            self.assertTrue(presets.create("Мой пресет"))
            presets.sliders["zoom"].setValue(150)
            presets._save()
            self.assertEqual(presets.manager.get("Мой пресет").zoom, 1.5)
            self.assertEqual(settings.current.preset, "Мой пресет")
            window.navigation.setCurrentRow(1)
            self.assertEqual(window.analysis.preset_box.currentText(), "Мой пресет")

            presets.set_banner_file(str(root / "ad.mp4"))
            presets.banner_sliders["banner_width"].setValue(70)
            presets.save_banner()
            saved = SettingsManager(settings.path).current
            self.assertEqual((saved.banner_enabled, saved.banner_width), (True, 70))
            presets.set_banner_file("")
            self.assertFalse(SettingsManager(settings.path).current.banner_enabled)

            # Пока идёт анализ, запуск заблокирован на обеих страницах.
            analysis, dashboard = window.analysis, window.dashboard
            dashboard.streams.set_urls(["twitch.tv/some_name"])
            analysis._task = object()
            analysis._update_buttons()
            self.assertFalse(analysis.live.start_button.isEnabled())
            self.assertFalse(analysis.live.streams.add_button.isEnabled())
            analysis._task = None
            analysis._update_buttons()
            dashboard.set_live(True)
            dashboard.streams.rows[0].edit.setText("twitch.tv/other_name")  # не разблокирует
            self.assertEqual(
                (dashboard.start_button.text(), dashboard.start_button.isEnabled()),
                ("Идёт анализ…", False),
            )
            dashboard.set_live(False)
            self.assertTrue(dashboard.start_button.isEnabled())

            window.close()
            self.assertEqual(SettingsManager(settings.path).current.pre_roll_seconds, 9)
            QThreadPool.globalInstance().waitForDone()
            app.processEvents()
            database.close()
