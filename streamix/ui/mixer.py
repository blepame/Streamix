"""Звуки дорожек в предпросмотре: файл читается один раз, дальше всё складывается в памяти."""

import threading
from pathlib import Path

import numpy as np

from streamix.clips import layers as tracks
from streamix.media.probe import MediaError
from streamix.media.stream import stream_ffmpeg

RATE = 48000
LONGEST = 20 * 60  # секунд: дальше часовой микс занял бы всю память


def decode(ffmpeg: str, path: str, cancel: threading.Event) -> np.ndarray:
    """Весь звук файла: отсчёты s16, по два на момент времени."""
    command = [ffmpeg, "-i", str(Path(path)), "-t", str(LONGEST), "-map", "0:a:0", "-vn",
               "-ac", "2", "-ar", str(RATE), "-f", "s16le", "pipe:1"]
    data = b"".join(stream_ffmpeg(command, RATE * 4, cancel))
    data = data[:len(data) // 4 * 4]
    if not data:
        raise MediaError(f"В файле нет звука: {Path(path).name}")
    return np.frombuffer(data, dtype=np.int16).reshape(-1, 2)


def mix(chunk: bytes, moment: float, layers: tracks.Layers, sounds: dict) -> bytes:
    """Порция звука клипа с секунды moment плюс всё, что в это время звучит на дорожках."""
    frames = len(chunk) // 4
    until = moment + frames / RATE
    result = None
    for layer in layers:
        if layer.kind != "sound" or layer.muted or layer.start >= until or layer.end <= moment:
            continue
        samples = sounds.get(layer.path)
        if samples is None:
            continue
        skip = max(round((layer.start - moment) * RATE), 0)  # слой начинается внутри порции
        inside = max(moment - layer.start, 0.0)
        first = round((layer.offset + inside) * RATE)
        count = min(frames - skip, len(samples) - first, round((layer.length - inside) * RATE))
        if count <= 0:
            continue
        ramp = np.linspace(tracks.gain(layer, inside), tracks.gain(layer, inside + count / RATE),
                           count, dtype=np.float32)[:, None]
        if result is None:
            result = np.frombuffer(chunk, dtype=np.int16).reshape(-1, 2).astype(np.float32)
        result[skip:skip + count] += samples[first:first + count] * ramp
    if result is None:
        return chunk
    return np.clip(result, -32768, 32767).astype(np.int16).tobytes()
