"""Пока идёт анализ, компьютер не должен засыпать. Экран гаснуть может."""

import ctypes
import sys

_CONTINUOUS, _SYSTEM_REQUIRED = 0x80000000, 0x00000001


def keep_awake(on: bool) -> None:
    """Действует на вызвавший поток: вызывать всегда из потока интерфейса."""
    if sys.platform == "win32":
        ctypes.windll.kernel32.SetThreadExecutionState(
            _CONTINUOUS | (_SYSTEM_REQUIRED if on else 0)
        )
