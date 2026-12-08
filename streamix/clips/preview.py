"""Декодирование кадров для предпросмотра. Сам кадр 9:16 собирается в интерфейсе."""

import subprocess
import threading
from collections.abc import Iterator
from typing import TYPE_CHECKING

from streamix.core.environment import NO_WINDOW
from streamix.media.probe import MediaError, MediaInfo
from streamix.media.stream import stream_ffmpeg
from streamix.media.ts import seek_args

if TYPE_CHECKING:
    from streamix.clips.banner import Banner

FPS = 30


def preview_size(info: MediaInfo, width: int) -> tuple[int, int]:
    """Чётные размеры уменьшенного кадра с пропорциями исходного."""
    width = min(width, info.width) // 2 * 2
    return max(width, 2), max(round(width * info.height / info.width / 2) * 2, 2)


def _command(ffmpeg: str, info: MediaInfo, start: float, size: tuple[int, int],
             banner: "Banner | None" = None) -> list[str]:
    """С banner кадры идут через фильтр баннера (ключ по цвету) и сохраняют прозрачность."""
    if banner is not None:
        before, after = banner.input_args(ffmpeg, FPS), []
        if not banner.still:
            before = [*before, "-ss", f"{start:.3f}"]
        chain, pixels = f"{banner.chain()},", "rgba"
    else:
        (before, after), chain, pixels = seek_args(info.path, start), "", "rgb24"
    return [ffmpeg, *before, "-i", str(info.path), *after, "-map", "0:v:0", "-an",
            "-vf", f"{chain}fps={FPS},scale={size[0]}:{size[1]}", "-pix_fmt", pixels]


def grab_frame(ffmpeg: str, info: MediaInfo, time: float, width: int = 960,
               banner: "Banner | None" = None):
    """(байты RGB или RGBA с banner, ширина, высота) одного кадра."""
    size = preview_size(info, width)
    depth = 4 if banner is not None else 3
    command = _command(ffmpeg, info, 0.0 if banner and banner.still else time, size, banner)
    command[1:1] = ["-v", "error"]
    command += ["-frames:v", "1", "-f", "rawvideo", "pipe:1"]
    try:
        result = subprocess.run(command, capture_output=True, timeout=60, creationflags=NO_WINDOW)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise MediaError(f"Предпросмотр не получился: {error}") from error
    if result.returncode or len(result.stdout) < size[0] * size[1] * depth:
        raise MediaError("Предпросмотр не получился: не удалось прочитать кадр.")
    return result.stdout[:size[0] * size[1] * depth], *size


def frames(
    ffmpeg: str, info: MediaInfo, start: float, duration: float, width: int,
    cancel: threading.Event, banner: "Banner | None" = None,
) -> Iterator[tuple[bytes, int, int]]:
    size = preview_size(info, width)
    command = _command(ffmpeg, info, start, size, banner)
    command += ["-t", f"{duration:.3f}", "-f", "rawvideo", "pipe:1"]
    length = size[0] * size[1] * (4 if banner is not None else 3)
    for chunk in stream_ffmpeg(command, length, cancel):
        if len(chunk) == length:
            yield chunk, *size


def audio_chunks(
    ffmpeg: str, info: MediaInfo, start: float, duration: float, rate: int,
    cancel: threading.Event,
) -> Iterator[bytes]:
    """PCM s16 стерео порциями длиной в один кадр предпросмотра."""
    before, after = seek_args(info.path, start)
    command = [ffmpeg, *before, "-i", str(info.path), *after, "-t", f"{duration:.3f}",
               "-map", "0:a:0", "-vn", "-ac", "2", "-ar", str(rate), "-f", "s16le", "pipe:1"]
    length = rate // FPS * 4
    for chunk in stream_ffmpeg(command, length, cancel):
        yield chunk.ljust(length, b"\0")
