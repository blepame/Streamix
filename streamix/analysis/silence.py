"""Где в отрезке видео стример молчит: по распознанной речи, а не по громкости.

Звук игры идёт всегда, поэтому тишина по громкости ничего не находит.
"""

import threading

import numpy as np

from streamix.analysis import HOP
from streamix.analysis.sounds import WINDOW, SoundClassifier
from streamix.media.probe import MediaInfo
from streamix.media.stream import stream_ffmpeg
from streamix.media.ts import seek_args

RATE = 16000
VOICE = 0.2    # вероятность речи, смеха или крика, с которой человека «слышно»
PADDING = 0.25  # столько тишины остаётся по краям, чтобы не резать слова


def voice_activity(
    ffmpeg: str, info: MediaInfo, start: float, duration: float, cancel: threading.Event,
    classifier: SoundClassifier | None = None,
) -> list[bool]:
    """Для каждого отрезка HOP: слышен ли голос."""
    if not info.has_audio:
        return []
    classifier = classifier or SoundClassifier()
    before, after = seek_args(info.path, start)
    command = [ffmpeg, *before, "-i", str(info.path), *after, "-t", f"{duration:.3f}",
               "-map", "0:a:0", "-vn", "-ac", "1", "-ar", str(RATE), "-f", "f32le", "pipe:1"]
    block = int(RATE * HOP)
    blocks = [np.frombuffer(chunk[:len(chunk) // 4 * 4], dtype=np.float32)
              for chunk in stream_ffmpeg(command, block * 4, cancel)]
    heard = []
    for number, samples in enumerate(blocks):
        # окно модели длиннее отрезка: берём и начало следующего
        window = np.concatenate(blocks[number:number + 2])[:WINDOW]
        heard.append(len(samples) > 0 and max(classifier.classify(window).values()) >= VOICE)
    return heard


def silences(heard: list[bool], start: float, shortest: float) -> list[tuple[float, float]]:
    """Отрезки без голоса не короче shortest секунд (в секундах исходника)."""
    result, first = [], None
    for number, voice in enumerate([*heard, True]):
        if not voice:
            first = number if first is None else first
        elif first is not None:
            a, b = start + first * HOP, start + number * HOP
            if b - a >= shortest:
                result.append((a + PADDING, b - PADDING))
            first = None
    return result
