"""Проверка окружения: FFmpeg, NVENC, свободное место."""

import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


@dataclass(frozen=True)
class FFmpegStatus:
    ffmpeg: str | None
    ffprobe: str | None
    nvenc: bool


def find_tool(name: str, directory: str = "") -> str | None:
    """Путь к программе: из указанной папки, иначе из PATH."""
    if directory:
        return shutil.which(name, path=directory)
    return shutil.which(name)


def nvenc_works(ffmpeg: str) -> bool:
    """Пробное кодирование: наличие кодека в списке ещё не значит, что он запустится."""
    command = [
        ffmpeg, "-hide_banner", "-loglevel", "error",
        "-f", "lavfi", "-i", "color=size=640x360:duration=0.2",
        "-c:v", "h264_nvenc", "-f", "null", "-",
    ]
    try:
        result = subprocess.run(command, capture_output=True, timeout=20, creationflags=NO_WINDOW)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0


def check_ffmpeg(directory: str = "") -> FFmpegStatus:
    ffmpeg = find_tool("ffmpeg", directory)
    ffprobe = find_tool("ffprobe", directory)
    return FFmpegStatus(ffmpeg, ffprobe, bool(ffmpeg) and nvenc_works(ffmpeg))


def free_space_bytes(folder: str) -> int | None:
    """Свободное место на диске папки; сама папка может ещё не существовать."""
    if not folder:
        return None
    path = Path(folder)
    for candidate in (path, *path.parents):
        if candidate.exists():
            try:
                return shutil.disk_usage(candidate).free
            except OSError:
                return None
    return None


def format_size(size: int) -> str:
    value = float(size)
    for unit in ("Б", "КБ", "МБ", "ГБ"):
        if value < 1024:
            return f"{value:.0f} {unit}" if unit == "Б" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} ТБ"
