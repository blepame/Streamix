"""Первичная оценка 0–100 по сигналам звука и изображения."""

import numpy as np

# Вклад сигнала в одиночку. Изображение само по себе не достигает порога 40.
WEIGHTS = {"laugh": 0.8, "shout": 0.7, "voice": 0.75, "surprise": 0.45, "video": 0.35,
           "chat_laugh": 0.75, "chat_activity": 0.5, "chat_reaction": 0.45}


def fit(values: np.ndarray, length: int) -> np.ndarray:
    """Обрезает или дополняет нулями до общей длины."""
    result = np.zeros(length)
    count = min(length, len(values))
    result[:count] = values[:count]
    return result


def timeline(signals: dict[str, np.ndarray]) -> np.ndarray:
    """Оценка каждого отрезка. Совпадение сигналов повышает её, сильного одного достаточно."""
    length = max((len(v) for v in signals.values()), default=0)
    remaining = np.ones(length)
    for name, values in signals.items():
        remaining *= 1 - WEIGHTS[name] * fit(values, length)
    return 100 * (1 - remaining)
