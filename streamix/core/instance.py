"""Одна копия программы на папку данных: две делили бы очередь расшифровки и ИИ."""

from pathlib import Path

from PySide6.QtCore import QLockFile


def single_instance(folder: Path) -> tuple[bool, QLockFile]:
    """(можно работать, замок). Замок нужно хранить, пока программа открыта."""
    lock = QLockFile(str(folder / "streamix.lock"))
    lock.setStaleLockTime(0)  # устаревшим считается только замок закрытой программы
    # Если замок не создать по другой причине (права, диск), запуск не блокируется.
    taken = not lock.tryLock(200) and lock.error() == QLockFile.LockError.LockFailedError
    return not taken, lock
