"""Анализ звука: громкость относительно фона, резкие звуки, смех и крик."""

import threading
from collections.abc import Callable
from dataclasses import dataclass

import numpy as np

from streamix.analysis import HOP
from streamix.analysis.baseline import ramp, rolling_median, smooth
from streamix.analysis.sounds import WINDOW, SoundClassifier
from streamix.media.probe import MediaInfo
from streamix.media.stream import stream_ffmpeg

RATE = 16000
BLOCK = int(RATE * HOP)


@dataclass(frozen=True)
class AudioSignals:
    loudness_db: np.ndarray  # RMS каждого отрезка
    excitement: np.ndarray   # 0..1: громко и в голосовом диапазоне
    surprise: np.ndarray     # 0..1: резкий скачок громкости
    laugh: np.ndarray        # 0..1, нули без модели звуков
    shout: np.ndarray        # 0..1, нули без модели звуков
    speech: np.ndarray       # вероятность речи; в оценке не участвует


def block_features(samples: np.ndarray) -> tuple[float, float]:
    """(громкость в дБ, доля энергии в диапазоне 300–3400 Гц)."""
    rms = float(np.sqrt(np.mean(samples * samples))) if len(samples) else 0.0
    loudness = 20 * np.log10(max(rms, 1e-5))
    power = np.abs(np.fft.rfft(samples)) ** 2
    frequencies = np.fft.rfftfreq(len(samples), 1 / RATE)
    total = power.sum()
    voice = power[(frequencies >= 300) & (frequencies <= 3400)].sum()
    return loudness, float(voice / total) if total > 0 else 0.0


def signals_from_features(
    loudness: np.ndarray, voice: np.ndarray, sounds: list[dict[str, float]] | None = None,
) -> AudioSignals:
    """sounds — вероятности модели для каждого отрезка, если она доступна."""
    base = rolling_median(loudness)
    audible = loudness > -45
    # На 4 дБ выше обычного — начало реакции, на 12 дБ — максимум.
    excitement = ramp(loudness - base, 4.0, 12.0) * (0.6 + 0.4 * ramp(voice, 0.2, 0.7)) * audible
    previous = np.array([
        np.median(loudness[max(i - 6, 0):i]) if i else loudness[0] for i in range(len(loudness))
    ])
    surprise = ramp(loudness - previous, 8.0, 20.0) * audible
    laugh = shout = speech = np.zeros(len(loudness))
    if sounds:
        probability = {
            key: np.array([s[key] for s in sounds]) for key in ("laugh", "shout", "speech")
        }
        laugh = ramp(probability["laugh"], 0.08, 0.45) * audible
        shout = ramp(probability["shout"], 0.08, 0.45) * audible
        speech = probability["speech"]
        # Громкость без человеческого голоса — скорее взрыв или музыка из игры.
        human = np.maximum.reduce(list(probability.values()))
        excitement = excitement * (0.35 + 0.65 * ramp(smooth(human), 0.05, 0.4))
    return AudioSignals(loudness, smooth(excitement), surprise, laugh, shout, speech)


def extract_audio(
    ffmpeg: str, info: MediaInfo, cancel: threading.Event,
    on_progress: Callable[[float], None] | None = None,
    classifier: SoundClassifier | None = None,
) -> tuple[list[float], list[float], list[dict[str, float]]]:
    """Сырые признаки по отрезкам: громкость, доля голоса, вероятности модели."""
    loudness, voice, sounds = [], [], []
    previous = None  # окну модели нужен звук двух соседних отрезков
    if info.has_audio:
        command = [ffmpeg, "-i", str(info.path), "-map", "0:a:0", "-ac", "1",
                   "-ar", str(RATE), "-f", "f32le", "pipe:1"]
        for chunk in stream_ffmpeg(command, BLOCK * 4, cancel):
            samples = np.frombuffer(chunk[:len(chunk) // 4 * 4], dtype=np.float32)
            if len(samples) < BLOCK // 4:
                continue
            if classifier and previous is not None:
                sounds.append(classifier.classify(np.concatenate((previous, samples))[:WINDOW]))
            previous = samples
            level, share = block_features(samples)
            loudness.append(level)
            voice.append(share)
            if on_progress and len(loudness) % 20 == 0:
                on_progress(min(len(loudness) * HOP / info.duration, 1.0))
    if classifier and previous is not None:
        sounds.append(classifier.classify(previous))
    return loudness, voice, sounds


def analyze_audio(
    ffmpeg: str, info: MediaInfo, cancel: threading.Event,
    on_progress: Callable[[float], None] | None = None,
    classifier: SoundClassifier | None = None,
) -> AudioSignals:
    loudness, voice, sounds = extract_audio(ffmpeg, info, cancel, on_progress, classifier)
    if not loudness:
        empty = np.zeros(0)
        return AudioSignals(empty, empty, empty, empty, empty, empty)
    return signals_from_features(np.array(loudness), np.array(voice), sounds)
