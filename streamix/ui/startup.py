"""Предупреждения при запуске: не выбрана папка для клипов или не работает FFmpeg."""

import logging
from pathlib import Path

from PySide6.QtWidgets import QFileDialog, QMessageBox

from streamix.core import environment
from streamix.core.constants import LISTS_DIR_NAME
from streamix.core.settings import SettingsManager
from streamix.ui import workers

log = logging.getLogger(__name__)

DOWNLOAD_HINT = (
    "Проще всего переустановить Streamix через StreamixSetup.exe: он сам скачает FFmpeg. "
    "Или укажите папку, где лежат ffmpeg.exe и ffprobe.exe."
)


class StartupGuide:
    def __init__(self, window, settings: SettingsManager):
        self.window = window
        self.settings = settings
        self._task = None

    def start(self) -> None:
        """Сначала папка, затем FFmpeg: окна не появляются одновременно."""
        self.ensure_library_folder()
        self.check_ffmpeg()

    # --- всё, что показывается пользователю (в тестах подменяется)

    def ask(self, title: str, text: str, action: str) -> bool:
        """Окно с кнопкой действия и «Позже». True, если выбрано действие."""
        box = QMessageBox(QMessageBox.Icon.Warning, title, text, parent=self.window)
        accept = box.addButton(action, QMessageBox.ButtonRole.AcceptRole)
        box.addButton("Позже", QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(accept)
        box.exec()
        return box.clickedButton() is accept

    def pick_folder(self, title: str) -> str:
        return QFileDialog.getExistingDirectory(self.window, title)

    # --- папка для клипов

    def ensure_library_folder(self) -> None:
        text = ("Папка для клипов не выбрана.\n\nБез неё Streamix не сможет анализировать "
                "стримы и видео: ему некуда сохранять клипы.")
        while not self.settings.current.library_root:
            if not self.ask("Выберите папку для клипов", text, "Выбрать папку…"):
                return
            folder = self.pick_folder("Папка для клипов")
            if not folder:
                continue  # диалог закрыли: напоминаем ещё раз, «Позже» остаётся доступным
            try:
                (Path(folder) / LISTS_DIR_NAME).mkdir(parents=True, exist_ok=True)
                self._remember(library_root=str(Path(folder)))
            except OSError as error:
                log.warning("Папка для клипов: %s", error)
                text = f"В эту папку нельзя сохранять:\n{error}\n\nВыберите другую."

    # --- FFmpeg

    def check_ffmpeg(self) -> None:
        directory = self.settings.current.ffmpeg_dir
        self._task = workers.Task(environment.ffmpeg_problem, directory)
        self._task.signals.done.connect(self.report_ffmpeg)
        self._task.signals.failed.connect(self.report_ffmpeg)
        workers.start(self._task)

    def report_ffmpeg(self, problem: str) -> None:
        text = f"{problem}\n\nБез FFmpeg анализ и нарезка не работают.\n{DOWNLOAD_HINT}"
        while problem:
            if not self.ask("Проблема с FFmpeg", text, "Выбрать папку FFmpeg…"):
                return
            folder = self.pick_folder("Папка с ffmpeg.exe и ffprobe.exe")
            if not folder:
                continue
            # Проверяется именно выбранная папка, без подмены другой копией.
            problem = environment.folder_problem(folder)
            if problem:
                text = f"{problem}\n\n{DOWNLOAD_HINT}"
                continue
            try:
                self._remember(ffmpeg_dir=str(Path(folder)))
            except OSError as error:
                log.warning("Папка FFmpeg: %s", error)
                problem = text = f"Не удалось сохранить настройки: {error}"

    def _remember(self, **changes) -> None:
        self.settings.update(**changes)
        # Иначе страница настроек при закрытии записала бы прежние значения.
        self.window.settings_page.load()
        self.window.dashboard.refresh()
