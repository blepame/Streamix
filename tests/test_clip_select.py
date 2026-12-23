"""Выбор нескольких клипов в списке: общий ответ и удаление."""

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMessageBox

from streamix.clips.presets import PresetManager
from streamix.core.database import Database, NewClip
from streamix.core.settings import SettingsManager
from streamix.ui.pages.library import LibraryPage


class SelectionTests(unittest.TestCase):
    def test_many_clips_are_rated_and_deleted_together(self):
        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            database = Database(root / "db.sqlite")
            ids = []
            for number in range(30):  # больше, чем карточек в первой порции
                path = root / f"{number:02}.mp4"
                path.write_bytes(b"x")
                ids.append(database.add_clip(NewClip(
                    streamer="Sky", title=f"Клип {number:02}", file_path=str(path),
                    stream_date="2026-12-01", duration=20, size_bytes=1, score=90,
                    event_start=1, event_end=2)))
            page = LibraryPage(database, SettingsManager(root / "s.json"),
                               PresetManager(root / "p.json"))
            page.resize(1100, 700)
            page.show()
            page.refresh()
            app.processEvents()
            grid = page.grid

            def click(row, keys=Qt.KeyboardModifier.NoModifier):
                point = grid.visualItemRect(grid.item(row)).topLeft() + QPoint(30, 60)
                QTest.mouseClick(grid.viewport(), Qt.MouseButton.LeftButton, keys, point)

            click(0)
            self.assertFalse(page.many_yes.isVisible())
            click(2, Qt.KeyboardModifier.ControlModifier)
            chosen = grid.selected_ids()
            self.assertEqual(len(chosen), 2)
            self.assertTrue(page.many_yes.isVisible())
            self.assertIsNone(page._selected())  # редактировать можно только один

            page.many_yes.click()
            self.assertEqual([database.feedback(i)[0] for i in chosen], [True, True])
            self.assertIn("✓", grid.card(0).rating.yes.text())
            page.refresh()
            self.assertEqual(grid.selected_ids(), chosen)  # обновление не сбрасывает выбор

            with mock.patch.object(QMessageBox, "question",
                                   return_value=QMessageBox.StandardButton.Yes), \
                    mock.patch("streamix.ui.pages.library.QFile.moveToTrash",
                               side_effect=lambda p: Path(p).unlink() or True):
                QTest.keyClick(grid, Qt.Key.Key_Delete)
                app.processEvents()
                self.assertEqual(len(database.existing_clips()), 28)
                grid.selectAll()
                self.assertEqual(len(grid.selected_ids()), 28)
                page.delete()
            self.assertEqual(database.existing_clips(), [])
            self.assertFalse(page.many_yes.isVisible())
            page.close()
            database.close()


if __name__ == "__main__":
    unittest.main()
