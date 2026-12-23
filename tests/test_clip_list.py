"""Список клипов: подгрузка карточек при прокрутке и обновление под окном просмотра."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QDialog

from streamix.core.database import Database, NewClip
from streamix.ui.clip_grid import BATCH, ID_ROLE, ClipGrid
from streamix.ui.pages.library import LibraryPage
from streamix.ui.viewer import ClipViewer


class ClipListTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.database = Database(Path(folder.name) / "library.db")
        self.addCleanup(self.database.close)
        for number in range(150):
            self.database.add_clip(NewClip(
                "s", f"c{number}", str(Path(folder.name) / f"c{number}.mp4"), "2026-12-01",
                30.0, 100 + number, 50, 0.0, 5.0,
            ))
        self.grid = ClipGrid(self.database)
        self.grid.resize(800, 600)
        self.grid.show()
        self.addCleanup(self.grid.close)
        self.grid.show_clips(self.database.recent_clips(1000))
        self.app.processEvents()

    def ids(self):
        return [self.grid.item(row).data(ID_ROLE) for row in range(self.grid.count())]

    def test_loading_more_keeps_place_and_adds_each_card_once(self):
        bar = self.grid.verticalScrollBar()
        for _ in range(3):
            loaded = self.grid.count()
            before = bar.maximum()
            bar.setValue(before)
            self.app.processEvents()
            self.assertGreater(self.grid.count(), loaded)
            self.assertEqual(bar.value(), before)
        self.assertGreater(self.grid.count(), BATCH)
        self.assertEqual(self.ids(), [c["id"] for c in self.grid.clips[:self.grid.count()]])

    def test_new_clips_on_top_keep_the_same_row_in_view(self):
        bar = self.grid.verticalScrollBar()
        bar.setValue(bar.maximum())
        self.app.processEvents()
        bar.setValue(bar.maximum() // 2)
        clips = list(self.grid.clips)
        self.grid.show_clips(clips[20:])
        self.app.processEvents()
        anchor, top = self.grid._anchor()
        self.grid.show_clips(clips)
        self.app.processEvents()
        item = self.grid.item(self.ids().index(anchor))
        self.assertEqual(self.grid.visualItemRect(item).top(), top)

    def test_list_refreshes_under_the_viewer_but_not_under_other_windows(self):
        for window, refreshed in ((ClipViewer.__new__(ClipViewer), True), (QDialog(), False)):
            page = mock.Mock()
            with mock.patch.object(QApplication, "activeModalWidget", return_value=window):
                LibraryPage._refresh_when_free(page)
            self.assertEqual(page.refresh.called, refreshed)


if __name__ == "__main__":
    unittest.main()
