"""Свой значок на панели задач Windows.

Python из Microsoft Store — упакованное приложение, и его значок побеждает идентификатор,
заданный для процесса. Поэтому идентификатор задаётся самому окну.
"""

import ctypes
import logging
import sys
import uuid
from pathlib import Path

log = logging.getLogger(__name__)

APP_ID = "Streamix.App"
PROJECT = Path(__file__).resolve().parents[2]
ICON_FILE = PROJECT / "streamix" / "assets" / "icon.ico"

_APP_MODEL = "9F4C2855-9F79-4B39-A8D0-E1D42DE1D5F3"
_PROPERTY_STORE = "886D8EEB-8CF2-4446-8D02-CDBA1DBDCF99"
RELAUNCH_COMMAND, RELAUNCH_ICON, RELAUNCH_NAME, USER_MODEL_ID = 2, 3, 4, 5
_VT_LPWSTR = 31


def relaunch_command() -> str:
    """Чем Windows запустит программу из закреплённого значка."""
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}"'
    return f'"{PROJECT / "run.bat"}"'


class _Guid(ctypes.Structure):
    _fields_ = [("bytes", ctypes.c_ubyte * 16)]

    @classmethod
    def of(cls, text: str) -> "_Guid":
        return cls((ctypes.c_ubyte * 16)(*uuid.UUID(text).bytes_le))


class _Key(ctypes.Structure):
    _fields_ = [("format", _Guid), ("number", ctypes.c_ulong)]


class _Variant(ctypes.Structure):
    _fields_ = [("type", ctypes.c_ushort), ("reserved", ctypes.c_ushort * 3),
                ("text", ctypes.c_wchar_p), ("padding", ctypes.c_void_p)]


def _method(store, index: int, *types):
    table = ctypes.cast(store, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    prototype = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, *types)
    function = prototype(table[index])
    return lambda *args: function(store, *args)


def _open_store(window_handle: int):
    shell = ctypes.WinDLL("shell32")
    shell.SHGetPropertyStoreForWindow.argtypes = [
        ctypes.c_void_p, ctypes.POINTER(_Guid), ctypes.POINTER(ctypes.c_void_p)
    ]
    store = ctypes.c_void_p()
    code = shell.SHGetPropertyStoreForWindow(
        window_handle, ctypes.byref(_Guid.of(_PROPERTY_STORE)), ctypes.byref(store)
    )
    if code:
        raise OSError(f"SHGetPropertyStoreForWindow: 0x{code & 0xFFFFFFFF:08X}")
    return store


def set_window_identity(window_handle: int) -> bool:
    """Отделяет окно от Python на панели задач. Неудача не мешает работе."""
    if sys.platform != "win32":
        return False
    values = (
        (RELAUNCH_COMMAND, relaunch_command()),
        (RELAUNCH_ICON, f"{ICON_FILE},0"),
        (RELAUNCH_NAME, "Streamix"),
        (USER_MODEL_ID, APP_ID),  # последним: после него Windows читает остальные
    )
    try:
        store = _open_store(window_handle)
        try:
            set_value = _method(store, 6, ctypes.POINTER(_Key), ctypes.POINTER(_Variant))
            for number, text in values:
                key = _Key(_Guid.of(_APP_MODEL), number)
                value = _Variant(type=_VT_LPWSTR, text=text)
                if set_value(ctypes.byref(key), ctypes.byref(value)):
                    raise OSError(f"Не задано свойство окна {number}")
            _method(store, 7)()  # Commit
        finally:
            _method(store, 2)()  # Release
    except OSError as error:
        log.warning("Значок на панели задач: %s", error)
        return False
    return True


def window_property(window_handle: int, number: int) -> str | None:
    """Прочитать заданное свойство окна (для проверки)."""
    store = _open_store(window_handle)
    try:
        get_value = _method(store, 5, ctypes.POINTER(_Key), ctypes.POINTER(_Variant))
        key, value = _Key(_Guid.of(_APP_MODEL), number), _Variant()
        if get_value(ctypes.byref(key), ctypes.byref(value)) or value.type != _VT_LPWSTR:
            return None
        return value.text
    finally:
        _method(store, 2)()
