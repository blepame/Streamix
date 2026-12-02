"""Запуск функций вне UI-потока."""

import logging

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal

log = logging.getLogger(__name__)


class _Signals(QObject):
    done = Signal(object)
    failed = Signal(str)


class Task(QRunnable):
    def __init__(self, function, *args):
        super().__init__()
        self.setAutoDelete(False)
        self.function = function
        self.args = args
        self.signals = _Signals()

    def run(self):
        try:
            result = self.function(*self.args)
        except Exception as error:
            log.exception("Фоновая задача завершилась с ошибкой")
            self.signals.failed.emit(str(error))
        else:
            self.signals.done.emit(result)


def start(task: Task) -> None:
    """Вызывающий хранит ссылку на task, пока не получит сигнал."""
    QThreadPool.globalInstance().start(task)
