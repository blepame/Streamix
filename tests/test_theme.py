import importlib.util
import os
import time
import unittest

HAS_QT = importlib.util.find_spec("PySide6") is not None


@unittest.skipUnless(HAS_QT, "PySide6 не установлен")
class ThemeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        cls.app = QApplication.instance() or QApplication([])

    def test_every_theme_is_readable(self):
        from streamix.ui.theme import THEMES, contrast

        for name, t in THEMES.items():
            for background in (t.window, t.surface, t.field, t.button):
                self.assertGreaterEqual(contrast(t.text, background), 4.5, (name, background))
            for background in (t.window, t.surface):
                self.assertGreaterEqual(contrast(t.muted, background), 3.5, (name, background))
            self.assertGreaterEqual(contrast(t.on_accent, t.accent), 3.5, name)
            self.assertGreaterEqual(contrast(t.on_second, t.second), 3.5, name)

    def test_every_theme_has_visible_arrows(self):
        from PySide6.QtGui import QImage

        from streamix.ui.theme import THEMES, chevron

        for name in THEMES:
            for way in ("up", "down"):
                image = QImage(chevron(way, name))
                self.assertFalse(image.isNull(), (name, way))
                alphas = {image.pixelColor(x, y).alpha()
                          for x in range(image.width()) for y in range(image.height())}
                self.assertTrue(0 in alphas and 255 in alphas, (name, way))

    def test_every_theme_has_a_check_mark(self):
        from PySide6.QtGui import QImage

        from streamix.ui.theme import ASSETS, THEMES

        for name in THEMES:
            self.assertFalse(QImage(str(ASSETS / f"check_{name}.png")).isNull(), name)

    def test_performance_mode_disables_animations(self):
        from PySide6.QtWidgets import QLabel, QStackedWidget

        from streamix.ui import animations

        stack = QStackedWidget()
        stack.addWidget(QLabel("a"))
        stack.addWidget(QLabel("b"))
        stack.show()
        animations.set_enabled(False)
        self.addCleanup(animations.set_enabled, True)
        animations.switch_page(stack, 1)
        self.assertEqual(stack.currentIndex(), 1)
        self.assertEqual(stack.findChildren(animations.PageFade), [])

    def test_menu_items_do_not_overlap_at_start(self):
        import tempfile
        from pathlib import Path

        from PySide6.QtCore import QThreadPool

        from streamix.core.database import Database
        from streamix.core.settings import SettingsManager
        from streamix.ui.main_window import MainWindow
        from streamix.ui.theme import apply_theme

        # Как при настоящем запуске: тема применена до создания окна.
        apply_theme(self.app, "classic")
        with tempfile.TemporaryDirectory() as folder:
            database = Database(Path(folder) / "db.sqlite")
            window = MainWindow(SettingsManager(Path(folder) / "s.json"), database)
            window.show()
            self.app.processEvents()
            nav = window.navigation
            rows = [nav.visualItemRect(nav.item(i)) for i in range(nav.count())]
            for upper, lower in zip(rows, rows[1:]):
                self.assertGreater(lower.top(), upper.bottom(), rows)
            window.close()
            QThreadPool.globalInstance().waitForDone()
            self.app.processEvents()
            database.close()

    @unittest.skipUnless(os.name == "nt", "только Windows")
    def test_window_gets_its_own_taskbar_identity(self):
        # Нужен настоящий оконный дескриптор: создаём скрытое окно Windows.
        import ctypes

        from streamix.ui import taskbar

        user32 = ctypes.windll.user32
        user32.CreateWindowExW.restype = ctypes.c_void_p
        handle = user32.CreateWindowExW(0, "STATIC", "x", 0, 0, 0, 1, 1, None, None, None, None)
        self.addCleanup(user32.DestroyWindow, ctypes.c_void_p(handle))
        self.assertTrue(taskbar.set_window_identity(handle))
        self.assertEqual(taskbar.window_property(handle, taskbar.USER_MODEL_ID), taskbar.APP_ID)
        self.assertTrue(taskbar.ICON_FILE.is_file())

    def test_animation_layers_remove_themselves(self):
        from PySide6.QtCore import QPointF
        from PySide6.QtWidgets import QLabel, QPushButton, QStackedWidget

        from streamix.ui.animations import PageFade, Ripple, switch_page

        button = QPushButton("x")
        stack = QStackedWidget()
        stack.addWidget(QLabel("a"))
        stack.addWidget(QLabel("b"))
        button.show()
        stack.show()
        Ripple(button, QPointF(3, 3)).run()
        switch_page(stack, 1)
        self.assertEqual(stack.currentIndex(), 1)
        self.assertTrue(button.findChildren(Ripple) and stack.findChildren(PageFade))
        started = time.time()
        while button.findChildren(Ripple) or stack.findChildren(PageFade):
            self.assertLess(time.time() - started, 5)
            self.app.processEvents()
            time.sleep(0.01)
