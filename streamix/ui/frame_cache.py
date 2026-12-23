"""Уменьшенные кадры и звук окна клипа в памяти: предпросмотр без запусков FFmpeg.

Запись эфира (MPEG-TS) не позволяет сразу перейти в нужное место: каждый переход стоит секунду-две.
Поэтому окно декодируется один раз при открытии редактора, дальше перемотка мгновенна.
"""

import logging
import threading
from collections.abc import Iterator

from PySide6.QtGui import QImage

from streamix.clips import preview
from streamix.media.probe import MediaInfo
from streamix.media.stream import stream_ffmpeg
from streamix.media.ts import seek_args
from streamix.ui.audio_out import RATE

log = logging.getLogger(__name__)

LONGEST = 6 * 60.0         # секунд в памяти; дальше читается как обычно
FRAME = RATE // preview.FPS * 4
END = b"\xff\xd9"          # конец кадра JPEG; внутри сжатых данных не встречается


class FrameCache:
    def __init__(self, low: float, high: float, width: int):
        self.low, self.high = low, min(high, low + LONGEST)
        self.width = width
        self.frames: list[bytes | None] = [None] * max(round((self.high - low) * preview.FPS), 0)
        self.sound: bytes | None = None
        self.to_end = False  # окно доходит до конца файла: дальше кадров нет нигде

    def load(self, ffmpeg: str, info: MediaInfo, cancel: threading.Event, first: float) -> None:
        """Читает окно целиком; начиная с секунды first — с неё играет клип."""
        first = min(max(first - 1.0, self.low), self.high)
        self.to_end = self.high >= info.duration - 0.1
        if info.has_audio:
            before, after = seek_args(info.path, self.low)
            command = [ffmpeg, *before, "-i", str(info.path), *after, "-t",
                       f"{self.high - self.low:.3f}", "-map", "0:a:0", "-vn", "-ac", "2",
                       "-ar", str(RATE), "-f", "s16le", "pipe:1"]
            self.sound = b"".join(stream_ffmpeg(command, RATE * 4, cancel, low_priority=True))
        for start, end in ((first, self.high), (self.low, first)):
            if end - start > 0.1:
                self._read(ffmpeg, info, start, end, cancel)
        if self.to_end:  # видео бывает чуть короче, чем записано в файле
            while self.frames and self.frames[-1] is None:
                self.frames.pop()

    def _read(self, ffmpeg, info, start: float, end: float, cancel: threading.Event) -> None:
        size = preview.preview_size(info, self.width)
        before, after = seek_args(info.path, start)
        command = [ffmpeg, *before, "-i", str(info.path), *after, "-t", f"{end - start:.3f}",
                   "-map", "0:v:0", "-an", "-vf",
                   f"fps={preview.FPS},scale={size[0]}:{size[1]}", "-c:v", "mjpeg", "-q:v", "4",
                   "-f", "image2pipe", "pipe:1"]
        number, rest = round((start - self.low) * preview.FPS), b""
        for chunk in stream_ffmpeg(command, 1 << 16, cancel, low_priority=True):
            *whole, rest = (rest + chunk).split(END)
            for frame in whole:
                if number < len(self.frames):
                    self.frames[number] = frame + END
                number += 1

    def _number(self, moment: float) -> int:
        return round((moment - self.low) * preview.FPS)

    def frame(self, moment: float) -> QImage | None:
        """Кадр этой секунды исходника, если он уже в памяти."""
        number = self._number(moment)
        if not 0 <= number < len(self.frames) or self.frames[number] is None:
            return None
        image = QImage.fromData(self.frames[number], "JPEG")
        return None if image.isNull() else image

    def piece(self, begin: float, length: float,
              with_sound: bool) -> tuple[Iterator, Iterator] | None:
        """(кадры, порции звука) отрезка или None, если он прочитан не весь."""
        first = self._number(begin)
        count = round(length * preview.FPS)
        if self.to_end and first >= 0:  # клип не длиннее файла, что бы ни говорили границы
            count = min(count, len(self.frames) - first)
        # последний кадр файла может не хватать: не повод запускать FFmpeg
        wanted = self.frames[first:min(first + count, len(self.frames) - 2)]
        if (first < 0 or first + count > len(self.frames) + 1 or not wanted
                or any(frame is None for frame in wanted) or (with_sound and self.sound is None)):
            return None
        video = (QImage.fromData(frame, "JPEG")
                 for frame in self.frames[first:first + count] if frame is not None)
        return video, self._chunks(begin, count) if with_sound else iter(())

    def _chunks(self, begin: float, count: int) -> Iterator[bytes]:
        start = round((begin - self.low) * RATE) * 4
        for number in range(count):
            chunk = self.sound[start + number * FRAME:start + (number + 1) * FRAME]
            yield chunk.ljust(FRAME, b"\0")
