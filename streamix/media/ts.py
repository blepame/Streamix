"""MPEG-TS (запись эфира) не имеет указателя опорных кадров.

Быстрый переход `-ss` перед `-i` в таком файле начинает звук с нужного места, а картинку — только
со следующего опорного кадра: до двух секунд кадр стоит при идущем звуке.
"""

import json
import subprocess
import threading
from pathlib import Path

from streamix.core.environment import NO_WINDOW
from streamix.media.probe import MediaError
from streamix.media.runner import run_ffmpeg

LEAD_SECONDS = 10.0  # на столько раньше начинается чтение перед точным переходом


def is_ts(path: Path) -> bool:
    return Path(path).suffix.lower() == ".ts"


def seek_args(path: Path, start: float) -> tuple[list[str], list[str]]:
    """(аргументы до -i, аргументы после -i) для точного перехода к start."""
    if not is_ts(path):
        return ["-ss", f"{start:.3f}"], []
    coarse = max(start - LEAD_SECONDS, 0.0)
    return ["-ss", f"{coarse:.3f}"], ["-ss", f"{start - coarse:.3f}"]


def repack(
    ffmpeg: str, source: Path, target: Path, duration: float, cancel: threading.Event,
    until: float | None = None,
) -> Path:
    """Копия в MP4 без перекодирования: в нём переход по времени точный."""
    run_ffmpeg(
        [ffmpeg, "-y", "-i", str(source), "-map", "0:v:0", "-map", "0:a:0?", "-c", "copy",
         *([] if until is None else ["-t", f"{until:.3f}"]),
         "-movflags", "+faststart", "-f", "mp4", str(target)],
        duration, cancel,
    )
    return target


def av_shift(ffprobe: str, path: Path) -> float:
    """На сколько секунд картинка начинается позже звука (0, если одной из дорожек нет)."""
    command = [ffprobe, "-v", "error", "-show_entries", "stream=codec_type,start_time",
               "-of", "json", str(path)]
    try:
        result = subprocess.run(command, capture_output=True, timeout=60, check=True,
                                creationflags=NO_WINDOW)
        starts = {s["codec_type"]: float(s.get("start_time", 0))
                  for s in json.loads(result.stdout)["streams"]}
    except (OSError, subprocess.SubprocessError, ValueError, KeyError) as error:
        raise MediaError(f"Не удалось проверить дорожки клипа: {error}") from error
    if "video" not in starts or "audio" not in starts:
        return 0.0
    return starts["video"] - starts["audio"]
