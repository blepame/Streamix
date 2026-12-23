"""Потоковое чтение декодированных данных из FFmpeg порциями фиксированного размера."""

import logging
import subprocess
import tempfile
import threading
from collections.abc import Iterator

from streamix.core.environment import NO_WINDOW
from streamix.media.probe import MediaError
from streamix.media.runner import Cancelled

log = logging.getLogger(__name__)
LOW_PRIORITY = getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0)


def stream_ffmpeg(command: list[str], chunk_bytes: int, cancel: threading.Event,
                  low_priority: bool = False) -> Iterator[bytes]:
    """Команда должна писать сырые данные в pipe:1. Последняя порция может быть короче."""
    if cancel.is_set():
        raise Cancelled()
    full = [command[0], "-hide_banner", "-nostdin", "-loglevel", "error", *command[1:]]
    with tempfile.TemporaryFile() as errors:
        try:
            process = subprocess.Popen(
                full, stdout=subprocess.PIPE, stderr=errors,
                creationflags=NO_WINDOW | (LOW_PRIORITY if low_priority else 0),
            )
        except OSError as error:
            raise MediaError(f"Не удалось запустить FFmpeg: {error}") from error
        try:
            while chunk := process.stdout.read(chunk_bytes):
                if cancel.is_set():
                    raise Cancelled()
                yield chunk
            process.wait()
            if process.returncode != 0:
                errors.seek(0)
                text = errors.read().decode("utf-8", "replace").strip()
                log.error("FFmpeg %s: %s", process.returncode, text)
                last = text.splitlines()[-1] if text else f"код {process.returncode}"
                raise MediaError(f"Ошибка FFmpeg: {last}")
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
            process.stdout.close()
