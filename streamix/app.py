"""Сборка приложения: настройки, база, окно."""

import ctypes
import logging
import os
import sys
from pathlib import Path

from PySide6.QtCore import QTimer
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication, QMessageBox

from streamix.core import update
from streamix.core.constants import APP_NAME
from streamix.core.database import Database
from streamix.core.instance import single_instance
from streamix.core.logging_setup import setup_logging
from streamix.core.migrate import migrate_from_store
from streamix.core.paths import AppPaths
from streamix.core.settings import SettingsManager
from streamix.ui import animations
from streamix.ui.animations import PressFeedback
from streamix.ui.main_window import MainWindow
from streamix.ui.startup import StartupGuide
from streamix.ui.taskbar import set_window_identity
from streamix.ui.theme import apply_theme
from streamix.ui.wheel_guard import WheelGuard


ICON_PATH = Path(__file__).parent / "assets" / "icon.png"


def run() -> int:
    if sys.platform == "win32":
        # Без своего идентификатора на панели задач остаётся значок Python.
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Streamix.App")
    if sys.platform == "win32" and getattr(sys, "frozen", False):
        # Пока объект жив, установщик обновления ждёт и не трогает файлы программы.
        ctypes.windll.kernel32.CreateMutexW(None, False, update.MUTEX_NAME)
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setWindowIcon(QIcon(str(ICON_PATH)))
    apply_theme(app)
    feedback = PressFeedback(app)
    app.installEventFilter(feedback)
    wheel_guard = WheelGuard(app)
    app.installEventFilter(wheel_guard)

    try:
        paths = AppPaths.default()
        paths.ensure()
        free, lock = single_instance(paths.data_dir)
        if not free:
            QMessageBox.information(
                None, APP_NAME, "Streamix уже запущен: откройте его на панели задач."
            )
            return 0
        setup_logging(paths.log_file)
        if getattr(sys, "frozen", False) and not os.environ.get("STREAMIX_DATA_DIR"):
            moved = migrate_from_store(paths)
            if moved:
                logging.info("Перенесены данные: %s", ", ".join(moved))
        settings = SettingsManager(paths.settings_file)
        database = Database(paths.database_file)
    except Exception as error:
        logging.exception("Ошибка запуска")
        QMessageBox.critical(None, APP_NAME, f"Не удалось запустить приложение:\n{error}")
        return 1

    apply_theme(app, settings.current.theme)
    animations.set_enabled(not settings.current.performance_mode)
    window = MainWindow(settings, database)
    set_window_identity(int(window.winId()))
    window.show()
    guide = StartupGuide(window, settings)
    QTimer.singleShot(0, guide.start)  # после того как окно появится на экране
    if settings.current.check_updates:
        QTimer.singleShot(3000, window.updater.check)
    try:
        return app.exec()
    finally:
        database.close()
        lock.unlock()
