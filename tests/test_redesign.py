import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QListWidget

from streamix.ui.live_cards import LiveCards, StreamState
from streamix.ui.pages.common import EmptyHint


class RedesignTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_live_cards_show_lag_and_stop(self):
        cards, stopped = LiveCards(), []
        cards.stop_requested.connect(stopped.append)
        cards.show_streams([StreamState("one", "live", 100, 95, 2), StreamState("two", "connecting")])
        first = cards.cards["one"]
        self.assertEqual((first.badge.property("level"), first.values[2].text()), ("high", "2"))
        cards.show_streams([StreamState("one", "live", 200, 95), StreamState("two", "failed", message="нет эфира")])
        self.assertIs(cards.cards["one"], first)  # карточка обновляется, а не создаётся заново
        self.assertEqual(first.badge.property("level"), "warning")
        self.assertIn("105", first.note.text())
        self.assertTrue(cards.cards["two"].stop_button.isHidden())
        first.stop_button.click()
        self.assertEqual(stopped, ["one"])
        cards.show_streams([])
        self.assertTrue(cards.isHidden())

    def test_empty_hint_follows_the_list(self):
        view = QListWidget()
        hint = EmptyHint(view, "пусто")
        self.assertFalse(hint.label.isHidden())
        view.addItem("x")
        self.assertTrue(hint.label.isHidden())
        view.clear()
        self.assertFalse(hint.label.isHidden())


if __name__ == "__main__":
    unittest.main()
