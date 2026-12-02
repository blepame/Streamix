"""Запись потока на диск короткими сегментами: из них вырезаются клипы."""

import csv
import logging
import subprocess
import tempfile
import threading
from dataclasses import dataclass
from pathlib import Path

from streamix.core.environment import NO_WINDOW
from streamix.media.probe import MediaError

log = logging.getLogger(__name__)

SEGMENT_SECONDS = 10


@dataclass(frozen=True)
class Segment:
    path: Path
    start: float  # секунды от начала записи
    end: float


class Recorder:
    """Копирует поток в FFmpeg без перекодирования."""

    def __init__(self, ffmpeg: str, stream, folder: Path):
        self.folder = folder
        self.failure = ""
        self._stream = stream
        self._list = folder / "segments.csv"
        self._stop = threading.Event()
        self._errors = tempfile.TemporaryFile()
        command = [
            ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-i", "pipe:0",
            "-map", "0:v:0", "-map", "0:a:0?", "-c", "copy",
            "-f", "segment", "-segment_time", str(SEGMENT_SECONDS), "-segment_format", "mpegts",
            "-segment_list", str(self._list), "-segment_list_type", "csv",
            str(folder / "seg_%06d.ts"),
        ]
        try:
            self._process = subprocess.Popen(
                command, stdin=subprocess.PIPE, stderr=self._errors, creationflags=NO_WINDOW
            )
        except OSError as error:
            raise MediaError(f"Не удалось запустить FFmpeg: {error}") from error
        self._thread = threading.Thread(target=self._copy, daemon=True)
        self._thread.start()

    def _copy(self) -> None:
        try:
            while not self._stop.is_set():
                data = self._stream.read(65536)
                if not data:
                    break
                self._process.stdin.write(data)
        except (OSError, ValueError) as error:
            if not self._stop.is_set():
                log.warning("Поток прерван: %s", error)
                self.failure = f"Поток прерван: {error}"
        finally:
            try:
                self._process.stdin.close()  # FFmpeg дописывает последний сегмент
            except OSError:
                pass

    @property
    def running(self) -> bool:
        return self._process.poll() is None

    def segments(self) -> list[Segment]:
        """Все полностью записанные сегменты."""
        try:
            text = self._list.read_text(encoding="utf-8")
        except OSError:
            return []
        result = []
        # Последняя строка без перевода строки может быть ещё не дописана.
        complete = text[:text.rfind("\n") + 1]
        for row in csv.reader(complete.splitlines()):
            result.append((self.folder / row[0], float(row[1]), float(row[2])))
        # Шкала Twitch начинается не с нуля: считаем время от первого сегмента.
        zero = result[0][1] if result else 0.0
        return [Segment(path, start - zero, end - zero) for path, start, end in result]

    def stop(self) -> None:
        self._stop.set()
        self._stream.close()  # прерывает блокирующее чтение
        self._thread.join(timeout=15)
        try:
            self._process.wait(timeout=15)
        except subprocess.TimeoutExpired:
            self._process.kill()
            self._process.wait()
        if self._process.returncode:
            self._errors.seek(0)
            log.warning("FFmpeg записи: %s", self._errors.read().decode("utf-8", "replace"))
        self._errors.close()
