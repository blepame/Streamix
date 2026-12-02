"""Умное кадрирование: окно 9:16 ставится туда, где на экране больше всего движения.

Положение выбирается один раз на клип, чтобы кадр не дёргался.
"""

import threading
from dataclasses import replace

import numpy as np

from streamix.clips.presets import Preset
from streamix.media.probe import MediaInfo
from streamix.media.stream import stream_ffmpeg

COLUMNS, ROWS = 160, 90


def window_position(column_motion: np.ndarray, visible: float) -> float:
    """Положение 0..1 окна шириной visible (доля кадра) с наибольшим движением."""
    width = max(int(round(len(column_motion) * visible)), 1)
    free = len(column_motion) - width
    if free <= 0 or column_motion.sum() <= 0:
        return 0.5
    # Постоянная мелкая рябь по всему кадру не должна перетягивать окно.
    weight = np.clip(column_motion - np.median(column_motion), 0, None)
    totals = np.convolve(weight, np.ones(width), mode="valid")
    if totals.max() <= 0:
        return 0.5
    # Среди почти равных окон берём середину, чтобы объект не оказался у края.
    best = np.flatnonzero(totals >= totals.max() * 0.98)
    return float(best[len(best) // 2] / free)


def resolve(
    preset: Preset, ffmpeg: str, info: MediaInfo, start: float, duration: float,
    cancel: threading.Event,
) -> Preset:
    """Для режима smart подбирает положение и возвращает обычное кадрирование."""
    if preset.mode != "smart":
        return preset
    command = [
        ffmpeg, "-ss", f"{start:.3f}", "-t", f"{duration:.3f}", "-i", str(info.path),
        "-map", "0:v:0", "-an", "-vf", f"fps=2,scale={COLUMNS}:{ROWS},format=gray",
        "-f", "rawvideo", "pipe:1",
    ]
    total, previous = np.zeros(COLUMNS), None
    for chunk in stream_ffmpeg(command, COLUMNS * ROWS, cancel):
        if len(chunk) < COLUMNS * ROWS:
            break
        frame = np.frombuffer(chunk, dtype=np.uint8).reshape(ROWS, COLUMNS).astype(np.int16)
        if previous is not None:
            # Верх и низ кадра обычно заняты интерфейсом игры.
            total += np.abs(frame - previous)[int(ROWS * 0.12):int(ROWS * 0.78)].mean(axis=0)
        previous = frame
    aspect = info.width * preset.crop_width / max(info.height * preset.crop_height, 1)
    first = int(COLUMNS * preset.crop_left)
    part = total[first:first + max(int(COLUMNS * preset.crop_width), 1)]
    return replace(preset, mode="crop", x=window_position(part, min((9 / 16) / aspect, 1.0)))
