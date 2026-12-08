"""Сведения о видеофайле через FFprobe."""

import json
import subprocess
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path

from streamix.core.environment import NO_WINDOW


IMAGES = {"png", "mjpeg", "webp", "bmp", "tiff"}


class MediaError(Exception):
    """Ошибка с сообщением, понятным пользователю."""


@dataclass(frozen=True)
class MediaInfo:
    path: Path
    duration: float
    width: int
    height: int
    fps: float
    video_codec: str
    audio_codec: str | None
    alpha: bool = False  # у кадров свой прозрачный фон

    @property
    def has_audio(self) -> bool:
        return self.audio_codec is not None


def probe(ffprobe: str, path: Path) -> MediaInfo:
    if not path.is_file():
        raise MediaError(f"Файл не найден: {path}")
    command = [
        ffprobe, "-v", "error", "-show_format", "-show_streams", "-of", "json", str(path),
    ]
    try:
        result = subprocess.run(command, capture_output=True, timeout=60, creationflags=NO_WINDOW)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise MediaError(f"Не удалось запустить FFprobe: {error}") from error
    if result.returncode != 0:
        raise MediaError("Файл повреждён или это не видео.")
    return parse_probe(path, json.loads(result.stdout.decode("utf-8", "replace")))


def parse_probe(path: Path, data: dict) -> MediaInfo:
    streams = data.get("streams", [])
    # Обложка в MP4/MKV тоже числится видеопотоком, её пропускаем.
    video = next(
        (s for s in streams if s.get("codec_type") == "video"
         and not s.get("disposition", {}).get("attached_pic")),
        None,
    )
    if video is None:
        raise MediaError("В файле нет видеодорожки.")
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
    try:
        width, height = int(video["width"]), int(video["height"])
        duration = data.get("format", {}).get("duration") or video.get("duration")
        # У картинки нет длительности: длина 0 означает неподвижный кадр.
        duration = 0.0 if duration in (None, "N/A") and video.get("codec_name") in IMAGES \
            else float(duration)
    except (KeyError, TypeError, ValueError) as error:
        raise MediaError("Не удалось определить длительность или размер кадра.") from error
    rotation = next(
        (int(s["rotation"]) for s in video.get("side_data_list", []) if "rotation" in s), 0
    )
    if rotation % 180:
        width, height = height, width
    try:
        fps = float(Fraction(video.get("avg_frame_rate") or "0"))
    except (ValueError, ZeroDivisionError):
        fps = 0.0
    return MediaInfo(
        path, duration, width, height, fps, video.get("codec_name", "?"),
        audio.get("codec_name", "?") if audio else None, has_alpha(video),
    )


def has_alpha(video: dict) -> bool:
    """Формат кадра с альфа-каналом; WebM хранит альфу отдельно и отмечает её тегом."""
    pixels = str(video.get("pix_fmt", ""))
    tags = {str(k).lower(): str(v) for k, v in (video.get("tags") or {}).items()}
    return (pixels.startswith(("yuva", "rgba", "bgra", "argb", "abgr", "gbrap", "ya"))
            or tags.get("alpha_mode") == "1")
