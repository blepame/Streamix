"""Декодирование кадров для предпросмотра. Сам кадр 9:16 собирается в интерфейсе."""

import subprocess
import threading
from collections.abc import Iterator

from streamix.core.environment import NO_WINDOW
from streamix.media.probe import MediaError, MediaInfo
from streamix.media.stream import stream_ffmpeg
from streamix.media.ts import seek_args

FPS = 30


def preview_size(info: MediaInfo, width: int) -> tuple[int, int]:
    """Чётные размеры уменьшенного кадра с пропорциями исходного."""
    width = min(width, info.width) // 2 * 2
    return max(width, 2), max(round(width * info.height / info.width / 2) * 2, 2)


def _command(ffmpeg: str, info: MediaInfo, start: float, size: tuple[int, int]) -> list[str]:
    before, after = seek_args(info.path, start)
    return [ffmpeg, *before, "-i", str(info.path), *after, "-map", "0:v:0", "-an",
            "-vf", f"fps={FPS},scale={size[0]}:{size[1]}", "-pix_fmt", "rgb24"]


def grab_frame(ffmpeg: str, info: MediaInfo, time: float, width: int = 960):
    """(байты RGB, ширина, высота) одного кадра."""
    size = preview_size(info, width)
    command = _command(ffmpeg, info, time, size)
    command[1:1] = ["-v", "error"]
    command += ["-frames:v", "1", "-f", "rawvideo", "pipe:1"]
    try:
        result = subprocess.run(command, capture_output=True, timeout=60, creationflags=NO_WINDOW)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise MediaError(f"Предпросмотр не получился: {error}") from error
    if result.returncode or len(result.stdout) < size[0] * size[1] * 3:
        raise MediaError("Предпросмотр не получился: не удалось прочитать кадр.")
    return result.stdout[:size[0] * size[1] * 3], *size


def frames(
    ffmpeg: str, info: MediaInfo, start: float, duration: float, width: int,
    cancel: threading.Event,
) -> Iterator[tuple[bytes, int, int]]:
    size = preview_size(info, width)
    command = _command(ffmpeg, info, start, size)
    command += ["-t", f"{duration:.3f}", "-f", "rawvideo", "pipe:1"]
    length = size[0] * size[1] * 3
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
