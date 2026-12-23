"""Окна обновления: проверка в фоне, вопрос пользователю, скачивание и установка.

Без нажатия «Обновить» ничего не скачивается и не устанавливается.
"""

import logging
import threading
from collections.abc import Callable

from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtWidgets import QApplication, QMessageBox, QProgressDialog, QWidget

from streamix import __version__
from streamix.core import update
from streamix.core.constants import APP_NAME
from streamix.ui import workers

log = logging.getLogger(__name__)

NOTES_LIMIT = 1500


class Updater(QObject):
    message = Signal(str)   # ход и итог проверки, для страницы настроек
    status = Signal(str, str)  # состояние для боковой панели (version_box.TEXTS) и новая версия
    _progress = Signal(int)

    def __init__(self, window: QWidget, busy: Callable[[], bool]):
        super().__init__(window)
        self.window, self.busy = window, busy
        self.can_install = update.installed()
        self.found: update.Release | None = None  # новая версия, если нашлась
        self._task = None
        self._manual = False
        self._cancel = threading.Event()
        self._dialog: QProgressDialog | None = None
        self._progress.connect(self._show_progress)

    def check(self, manual: bool = False) -> None:
        """manual — по кнопке: тогда сообщается и о том, что обновлять нечего."""
        if self._task or self._dialog:
            return
        self._manual = manual
        if manual:
            self.message.emit("Проверяю обновления…")
        self.status.emit("checking", "")
        self._start(workers.Task(update.latest_release), self._checked, self._check_failed)

    def _start(self, task, done, failed) -> None:
        self._task = task
        task.signals.done.connect(done)
        task.signals.failed.connect(failed)
        workers.start(task)

    def _check_failed(self, text: str) -> None:
        self._task = None
        self.status.emit("failed", "")
        if self._manual:  # при запуске без интернета не беспокоим
            self.message.emit(text)

    def _checked(self, release: update.Release) -> None:
        self._task = None
        if not update.is_newer(release.version, __version__):
            self.found = None
            self.status.emit("latest", "")
            self.message.emit(f"У вас последняя версия: {__version__}.")
            return
        self.found = release
        self.status.emit("available", release.version)
        self.message.emit(f"Доступна версия {release.version}.")
        if self.can_install:
            self._offer(release)

    def update_now(self) -> None:
        """Кнопка «Обновить» на боковой панели."""
        if self.found and self.can_install:
            self._offer(self.found)

    def _offer(self, release: update.Release) -> None:
        if self._task or self._dialog:  # уже скачивается
            return
        if QApplication.activeModalWidget():  # открыт редактор или другое окно: подождём
            QTimer.singleShot(5000, lambda: self._offer(release))
            return
        if not self._ask(release):
            return
        if self.busy():
            self._tell("Сначала дождитесь конца анализа или отправки в TikTok, "
                       "затем нажмите «Обновить» внизу слева.")
            return
        self._download(release)

    def _ask(self, release: update.Release) -> bool:
        box = QMessageBox(self.window)
        box.setWindowTitle(APP_NAME)
        box.setText(f"Вышла версия {release.version}. У вас {__version__}.")
        notes = release.notes[:NOTES_LIMIT] or "Список изменений не указан."
        box.setInformativeText(
            f"{notes}\n\nПрограмма закроется, обновится и откроется снова. "
            "Настройки, оценки и клипы сохранятся."
        )
        accept = box.addButton("Обновить", QMessageBox.ButtonRole.AcceptRole)
        box.addButton("Позже", QMessageBox.ButtonRole.RejectRole)
        box.exec()
        return box.clickedButton() is accept

    def _tell(self, text: str) -> None:
        self.message.emit(text)
        QMessageBox.information(self.window, APP_NAME, text)

    def _download(self, release: update.Release) -> None:
        self._cancel = threading.Event()
        self._dialog = QProgressDialog("Скачиваю обновление…", "Отмена", 0, 100, self.window)
        self._dialog.setWindowTitle(APP_NAME)
        self._dialog.setMinimumDuration(0)
        self._dialog.setAutoClose(False)
        self._dialog.setAutoReset(False)
        self._dialog.setModal(True)  # пока качается, анализ не запустить
        self._dialog.canceled.connect(self._cancel.set)
        self._dialog.show()
        cancel = self._cancel
        task = workers.Task(
            update.download, release, update.download_folder(), cancel,
            lambda part: self._progress.emit(int(part * 100)),
        )
        self._start(task, self._downloaded, self._download_failed)

    def _show_progress(self, value: int) -> None:
        if self._dialog and not self._cancel.is_set():
            self._dialog.setValue(value)

    def _close_dialog(self) -> None:
        dialog, self._dialog, self._task = self._dialog, None, None
        if dialog:
            dialog.canceled.disconnect()
            dialog.close()
            dialog.deleteLater()

    def _downloaded(self, installer) -> None:
        cancelled = self._cancel.is_set()
        self._close_dialog()
        if installer is None or cancelled:
            self.message.emit("Обновление отменено.")
            return
        if self.busy():
            self._tell("Идёт работа с видео, обновление отложено.")
            return
        try:
            update.install(installer)
        except update.UpdateError as error:
            self._tell(str(error))
            return
        self.window.close()

    def _download_failed(self, text: str) -> None:
        self._close_dialog()
        self._tell(text)

    def shutdown(self) -> None:
        self._cancel.set()
