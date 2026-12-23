"""Воспроизведение PCM через Windows (winmm) без дополнительных библиотек.

Формат: 48 кГц, стерео, 16 бит. Используется только предпросмотром.
"""

import ctypes
import sys
import threading
from collections import deque

import numpy as np

RATE = 48000
FRAME_BYTES = 4  # два канала по 16 бит
_WAVE_MAPPER = 0xFFFFFFFF
_DONE = 0x1


class AudioError(Exception):
    pass


def scale_volume(data: bytes, volume: float) -> bytes:
    """Громкость 1.0 — без изменений; перегрузка обрезается."""
    if volume == 1.0:
        return data
    samples = np.frombuffer(data, dtype=np.int16).astype(np.float32) * volume
    return np.clip(samples, -32768, 32767).astype(np.int16).tobytes()


class _Format(ctypes.Structure):
    _fields_ = [("tag", ctypes.c_ushort), ("channels", ctypes.c_ushort),
                ("rate", ctypes.c_uint), ("bytes_per_second", ctypes.c_uint),
                ("align", ctypes.c_ushort), ("bits", ctypes.c_ushort), ("extra", ctypes.c_ushort)]


class _Header(ctypes.Structure):
    _fields_ = [("data", ctypes.c_void_p), ("length", ctypes.c_uint),
                ("recorded", ctypes.c_uint), ("user", ctypes.c_size_t),
                ("flags", ctypes.c_uint), ("loops", ctypes.c_uint),
                ("next", ctypes.c_void_p), ("reserved", ctypes.c_size_t)]


class AudioOutput:
    """Все методы вызываются из одного потока."""

    def __init__(self):
        if sys.platform != "win32":
            raise AudioError("Звук в предпросмотре есть только в Windows.")
        self._api = ctypes.WinDLL("winmm")
        handle_type = ctypes.c_void_p
        header = ctypes.POINTER(_Header)
        self._api.waveOutOpen.argtypes = [
            ctypes.POINTER(handle_type), ctypes.c_uint, ctypes.POINTER(_Format),
            ctypes.c_size_t, ctypes.c_size_t, ctypes.c_uint,
        ]
        for name in ("waveOutPause", "waveOutRestart"):
            getattr(self._api, name).argtypes = [handle_type]
        for name in ("waveOutPrepareHeader", "waveOutWrite", "waveOutUnprepareHeader"):
            getattr(self._api, name).argtypes = [handle_type, header, ctypes.c_uint]
        self._api.waveOutReset.argtypes = [handle_type]
        self._api.waveOutClose.argtypes = [handle_type]
        self._handle = handle_type()
        form = _Format(1, 2, RATE, RATE * FRAME_BYTES, FRAME_BYTES, 16, 0)
        code = self._api.waveOutOpen(
            ctypes.byref(self._handle), _WAVE_MAPPER, ctypes.byref(form), 0, 0, 0
        )
        if code:
            raise AudioError(f"Не удалось открыть устройство вывода звука (код {code}).")
        self._queue: deque = deque()  # (заголовок, буфер) живут, пока Windows их играет
        self._pause = threading.Event()

    def _release(self) -> None:
        while self._queue and self._queue[0][0].flags & _DONE:
            header, _buffer = self._queue.popleft()
            self._api.waveOutUnprepareHeader(
                self._handle, ctypes.byref(header), ctypes.sizeof(header)
            )

    def write(self, data: bytes, cancel: threading.Event, depth: int) -> None:
        """Ставит кусок в очередь; ждёт, пока в ней не больше depth кусков."""
        buffer = ctypes.create_string_buffer(data, len(data))
        header = _Header(data=ctypes.addressof(buffer), length=len(data))
        size = ctypes.sizeof(header)
        if (self._api.waveOutPrepareHeader(self._handle, ctypes.byref(header), size)
                or self._api.waveOutWrite(self._handle, ctypes.byref(header), size)):
            raise AudioError("Устройство вывода звука перестало отвечать.")
        self._queue.append((header, buffer))
        waited = 0.0
        self._release()
        while len(self._queue) > depth and not cancel.is_set():
            self._pause.wait(0.004)
            waited += 0.004
            if waited > 2:
                raise AudioError("Устройство вывода звука перестало отвечать.")
            self._release()

    def pause(self) -> None:
        """Замирает на текущем отсчёте: очередь остаётся."""
        self._api.waveOutPause(self._handle)

    def resume(self) -> None:
        self._api.waveOutRestart(self._handle)

    def close(self) -> None:
        if self._handle:
            self._api.waveOutReset(self._handle)  # помечает все куски сыгранными
            self._release()
            self._api.waveOutClose(self._handle)
            self._handle = None
