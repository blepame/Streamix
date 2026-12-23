"""Запуск FFmpeg с прогрессом и отменой."""

import logging
import subprocess
import tempfile
import threading
from collections.abc import Callable

from streamix.core.environment import NO_WINDOW
from streamix.media.probe import MediaError

log = logging.getLogger(__name__)


class Cancelled(Exception):
    pass


def run_ffmpeg(
    command: list[str],
    duration: float,
    cancel: threading.Event,
    on_progress: Callable[[float], None] | None = None,
    low_priority: bool = False,
) -> None:
    """Выполняет команду; on_progress получает долю готовности 0..1."""
    if cancel.is_set():
        raise Cancelled()
    flags = NO_WINDOW
    if low_priority:  # анализ эфира и игра важнее
        flags |= getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0)
    full = [command[0], "-hide_banner", "-nostdin", "-loglevel", "error",
            "-progress", "pipe:1", "-nostats", *command[1:]]
    # stderr в файл: непрочитанный канал мог бы заблокировать FFmpeg.
    with tempfile.TemporaryFile() as errors:
        try:
            process = subprocess.Popen(
                full, stdout=subprocess.PIPE, stderr=errors, creationflags=flags
            )
        except OSError as error:
            raise MediaError(f"Не удалось запустить FFmpeg: {error}") from error

        def watch():
            while process.poll() is None:
                if cancel.wait(0.1):
                    process.kill()
                    return

        watcher = threading.Thread(target=watch, daemon=True)
        watcher.start()
        try:
            for line in process.stdout:
                key, _, value = line.decode("ascii", "replace").strip().partition("=")
                if key == "out_time_us" and value.isdigit() and on_progress and duration > 0:
                    on_progress(min(int(value) / 1_000_000 / duration, 1.0))
            process.wait()
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
            process.stdout.close()
            watcher.join()
        if cancel.is_set():
            raise Cancelled()
        if process.returncode != 0:
            errors.seek(0)
            text = errors.read().decode("utf-8", "replace").strip()
            log.error("FFmpeg %s: %s", process.returncode, text)
            last = text.splitlines()[-1] if text else f"код {process.returncode}"
            raise MediaError(f"Ошибка FFmpeg: {last}")
