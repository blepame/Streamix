"""Проверка окружения: FFmpeg, NVENC, свободное место."""

import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


@dataclass(frozen=True)
class FFmpegStatus:
    ffmpeg: str | None
    ffprobe: str | None
    nvenc: bool


def bundled_tool_folders(app_folder: Path) -> list[Path]:
    """Куда установщик кладёт FFmpeg: ffmpeg\bin или ffmpeg\<версия>\bin, новые версии первыми."""
    root = app_folder / "ffmpeg"
    return [root / "bin", *sorted(root.glob("*/bin"), reverse=True)]


def search_folders(directory: Path) -> list[Path]:
    """Сама папка и то, где в ней обычно лежат программы: bin, <версия>\\bin, ffmpeg\\<версия>\\bin."""
    nested = []
    for pattern in ("bin", "*/bin", "*/*/bin"):
        nested += sorted(directory.glob(pattern), reverse=True)  # новые версии первыми
    return [directory, *nested]


def find_in(name: str, directory: str) -> str | None:
    """Программа в указанной папке или вложенных в неё."""
    for folder in search_folders(Path(directory)):
        if found := shutil.which(name, path=str(folder)):
            return found
    return None


def find_tool(name: str, directory: str = "") -> str | None:
    """Путь к программе: папка из настроек, затем папка установки, затем PATH.

    Неверно указанная папка не оставляет программу без FFmpeg.
    """
    if directory and (found := find_in(name, directory)):
        return found
    if getattr(sys, "frozen", False):
        for folder in bundled_tool_folders(Path(sys.executable).parent):
            if found := shutil.which(name, path=str(folder)):
                return found
    return shutil.which(name)


_nvenc_checked: set[str] = set()


def nvenc_works(ffmpeg: str) -> bool:
    """Пробное кодирование: наличие кодека в списке ещё не значит, что он запустится.

    Удача запоминается до закрытия программы, неудача проверяется снова: она бывает временной.
    """
    if ffmpeg in _nvenc_checked:
        return True
    command = [
        ffmpeg, "-hide_banner", "-loglevel", "error",
        "-f", "lavfi", "-i", "color=size=640x360:duration=0.2",
        "-c:v", "h264_nvenc", "-f", "null", "-",
    ]
    try:
        result = subprocess.run(command, capture_output=True, timeout=20, creationflags=NO_WINDOW)
    except (OSError, subprocess.TimeoutExpired):
        return False
    if result.returncode == 0:
        _nvenc_checked.add(ffmpeg)
    return result.returncode == 0


def check_ffmpeg(directory: str = "") -> FFmpegStatus:
    ffmpeg = find_tool("ffmpeg", directory)
    ffprobe = find_tool("ffprobe", directory)
    return FFmpegStatus(ffmpeg, ffprobe, bool(ffmpeg) and nvenc_works(ffmpeg))


def _tool_problem(name: str, path: str | None) -> str:
    """Пустая строка, если программа найдена и запускается."""
    if not path:
        return f"{name}.exe не найден."
    try:
        result = subprocess.run(
            [path, "-version"], capture_output=True, timeout=20, creationflags=NO_WINDOW
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        return f"{name}.exe не запускается: {error}"
    if result.returncode:
        return f"{name}.exe не запускается (код {result.returncode}): возможно, файл повреждён."
    return ""


def ffmpeg_problem(directory: str = "") -> str:
    """Что мешает работе FFmpeg и FFprobe; пустая строка, если всё в порядке."""
    problems = [_tool_problem(n, find_tool(n, directory)) for n in ("ffmpeg", "ffprobe")]
    return "\n".join(p for p in problems if p)


def folder_problem(directory: str) -> str:
    """То же для конкретной папки, без поиска в других местах."""
    found = {name: find_in(name, directory) for name in ("ffmpeg", "ffprobe")}
    missing = [f"{name}.exe" for name, path in found.items() if not path]
    if missing:
        return f"В выбранной папке нет файлов {' и '.join(missing)}."
    return "\n".join(p for p in (_tool_problem(n, path) for n, path in found.items()) if p)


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
