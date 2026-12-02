"""Анализ изображения: насколько сильно меняется картинка по сравнению с обычным."""

import threading
from collections.abc import Callable
from dataclasses import dataclass

import numpy as np

from streamix.analysis import HOP
from streamix.analysis.baseline import ramp, rolling_median, smooth
from streamix.media.probe import MediaInfo
from streamix.media.stream import stream_ffmpeg

WIDTH, HEIGHT = 160, 90
FPS = 4
PER_HOP = int(FPS * HOP)


@dataclass(frozen=True)
class VideoSignals:
    change: np.ndarray  # 0..1
    motion: np.ndarray  # сырая разница кадров, нужна для метрик клипа


def signals_from_motion(motion: np.ndarray) -> VideoSignals:
    base = rolling_median(motion)
    # Порог растёт вместе с обычной подвижностью: в динамичной игре движение — норма.
    return VideoSignals(smooth(ramp(motion, base * 1.8 + 4, base * 4 + 20)), motion)


def extract_motion(
    ffmpeg: str, info: MediaInfo, cancel: threading.Event,
    on_progress: Callable[[float], None] | None = None,
) -> list[float]:
    command = [
        # Для оценки движения хватает опорных кадров без сглаживания. Аппаратное
        # декодирование здесь медленнее: кадры приходится копировать из видеопамяти.
        ffmpeg, "-skip_frame", "noref", "-skip_loop_filter", "all",
        "-i", str(info.path), "-map", "0:v:0", "-an",
        "-vf", f"fps={FPS},scale={WIDTH}:{HEIGHT}:flags=fast_bilinear,format=gray",
        "-f", "rawvideo", "pipe:1",
    ]
    size = WIDTH * HEIGHT
    motion, pending, previous = [], [], None
    for chunk in stream_ffmpeg(command, size, cancel):
        if len(chunk) < size:
            break
        frame = np.frombuffer(chunk, dtype=np.uint8).astype(np.int16)
        pending.append(0.0 if previous is None else float(np.abs(frame - previous).mean()))
        previous = frame
        if len(pending) == PER_HOP:
            motion.append(max(pending))
            pending.clear()
            if on_progress and len(motion) % 20 == 0:
                on_progress(min(len(motion) * HOP / info.duration, 1.0))
    if pending:
        motion.append(max(pending))
    return motion


def analyze_video(
    ffmpeg: str, info: MediaInfo, cancel: threading.Event,
    on_progress: Callable[[float], None] | None = None,
) -> VideoSignals:
    motion = extract_motion(ffmpeg, info, cancel, on_progress)
    return signals_from_motion(np.array(motion)) if motion else VideoSignals(np.zeros(0), np.zeros(0))
