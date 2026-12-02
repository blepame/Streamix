"""Сравнение с обычным уровнем самого стрима, а не с общим порогом."""

import numpy as np

from streamix.analysis import HOP


def rolling_median(values: np.ndarray, seconds: float = 180.0) -> np.ndarray:
    """Медиана в окне вокруг каждой точки (считается с шагом в 5 с и интерполируется)."""
    count = len(values)
    if count == 0:
        return values.copy()
    half = int(seconds / HOP / 2)
    step = int(5 / HOP)
    centers = np.arange(0, count + step, step).clip(max=count - 1)
    medians = [np.median(values[max(c - half, 0):c + half + 1]) for c in centers]
    return np.interp(np.arange(count), centers, medians)


def ramp(values: np.ndarray, low, high) -> np.ndarray:
    """0 ниже low, 1 выше high, между ними линейно."""
    return np.clip((values - low) / np.maximum(np.subtract(high, low), 1e-9), 0.0, 1.0)


def smooth(values: np.ndarray, points: int = 3) -> np.ndarray:
    if len(values) < points:
        return values.copy()
    padded = np.pad(values, points // 2, mode="edge")
    return np.convolve(padded, np.ones(points) / points, mode="valid")[:len(values)]
