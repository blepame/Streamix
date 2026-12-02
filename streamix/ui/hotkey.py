"""Системная горячая клавиша Windows: работает, пока открыт браузер или игра."""

import ctypes
import sys
from ctypes import wintypes

from PySide6.QtCore import QAbstractNativeEventFilter
from PySide6.QtWidgets import QApplication

TITLE = "Ctrl+Shift+F9"
_MODIFIERS = 0x0002 | 0x0004 | 0x4000  # Ctrl, Shift, без автоповтора
_KEY = 0x78  # F9
_WM_HOTKEY = 0x0312
_ID = 0x5C1F


class GlobalHotkey(QAbstractNativeEventFilter):
    def __init__(self, callback):
        super().__init__()
        self.callback = callback
        self._window = None

    def register(self, window_handle: int) -> bool:
        """False, если сочетание занято другой программой."""
        self.unregister()
        if sys.platform != "win32":
            return False
        if not ctypes.windll.user32.RegisterHotKey(
            wintypes.HWND(window_handle), _ID, _MODIFIERS, _KEY
        ):
            return False
        self._window = window_handle
        QApplication.instance().installNativeEventFilter(self)
        return True

    def unregister(self) -> None:
        if self._window is None:
            return
        ctypes.windll.user32.UnregisterHotKey(wintypes.HWND(self._window), _ID)
        QApplication.instance().removeNativeEventFilter(self)
        self._window = None

    def nativeEventFilter(self, _kind, message):
        event = wintypes.MSG.from_address(int(message))
        if event.message == _WM_HOTKEY and event.wParam == _ID:
            self.callback()
            return True, 0
        return False, 0
