"""Кадры из эфиров: на них в «Пресетах» показано, где у стримера веб-камера.

Кадры лежат в папке данных программы и никуда не отправляются.
"""

import subprocess
import time
from pathlib import Path

from streamix.clips.naming import safe_name
from streamix.clips.presets import streamer_key
from streamix.core.environment import NO_WINDOW

FOLDER = "frames"
KEEP = 6               # столько последних кадров хранится на стримера
SECOND_AFTER = 300     # в начале эфира часто висит заставка: второй кадр берётся скоро
EVERY_SECONDS = 1800


def _folder(root: Path, streamer: str) -> Path:
    return root / FOLDER / safe_name(streamer_key(streamer))


def frames(root: Path, streamer: str) -> list[Path]:
    """Сохранённые кадры стримера, новые первыми."""
    return sorted(_folder(root, streamer).glob("*.jpg"), reverse=True)


def streamers(root: Path) -> list[str]:
    """Стримеры, у которых есть хотя бы один кадр."""
    return sorted(p.name for p in (root / FOLDER).glob("*") if any(p.glob("*.jpg")))


def save_frame(ffmpeg: str, video: Path, root: Path, streamer: str) -> Path:
    folder = _folder(root, streamer)
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"{time.time_ns()}.jpg"
    # Файл пишет сама программа: Python из Microsoft Store подменяет папку AppData только
    # для себя, и FFmpeg не нашёл бы созданную папку.
    picture = subprocess.run(
        [ffmpeg, "-v", "error", "-i", str(video), "-frames:v", "1",
         "-vf", "scale=960:-2", "-q:v", "3", "-c:v", "mjpeg", "-f", "image2pipe", "pipe:1"],
        check=True, capture_output=True, timeout=60, creationflags=NO_WINDOW,
    ).stdout
    target.write_bytes(picture)
    for old in frames(root, streamer)[KEEP:]:
        old.unlink(missing_ok=True)
    return target
