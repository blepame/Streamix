"""Метрики всего клипа и новая (проверяемая) формула отбора.

Формула выведена по первым оценкам двух пользователей: удачные клипы отличались движением
на экране по всей длине, долгой громкой речью и смехом в чате; всплески чата не помогали.
Выборка мала, поэтому это отдельный режим, а не замена прежнего отбора.
"""

from dataclasses import replace

import numpy as np

from streamix.analysis import HOP
from streamix.detection.events import Event

MODES = ("classic", "new", "chat")
# Типичное движение исходного кадра: у неудачных клипов 2–8, у удачных 13–25.
MOTION_LOW, MOTION_HIGH = 6.0, 15.0
WINDOW_BEFORE, WINDOW_AFTER, WINDOW_MIN = 6.0, 6.0, 20.0


def clip_metrics(
    start: float, end: float, loudness: np.ndarray, excitement: np.ndarray,
    speech: np.ndarray, motion: np.ndarray,
) -> dict[str, float]:
    """Числа по всему отрезку [start, end]; пропущенные ряды считаются нулями."""

    def part(values: np.ndarray) -> np.ndarray:
        return values[max(int(start / HOP), 0):max(int(np.ceil(end / HOP)), 0)]

    levels, raised, talk, moved = (part(v) for v in (loudness, excitement, speech, motion))
    return {
        "motion": round(float(np.median(moved)), 2) if len(moved) else 0.0,
        "raised": round(float(np.mean(raised > 0.35)), 3) if len(raised) else 0.0,
        "speech": round(float(np.mean(talk > 0.3)), 3) if len(talk) else 0.0,
        "spread": round(float(np.percentile(levels, 90) - np.percentile(levels, 10)), 1)
        if len(levels) else 0.0,
    }


def motion_level(metrics: dict) -> float:
    return float(np.clip((metrics.get("motion", 0.0) - MOTION_LOW) / (MOTION_HIGH - MOTION_LOW), 0, 1))


def new_score(features: dict, metrics: dict) -> int:
    get = features.get
    total = (0.40 * get("chat_laugh_max", 0.0) + 0.35 * get("voice_mean", 0.0)
             + 0.30 * motion_level(metrics) + 0.15 * get("laugh_max", 0.0)
             + 0.05 * get("chat_reaction_max", 0.0))
    return int(round(100 * min(total, 1.0)))


def chat_score(score: int, features: dict) -> int:
    """Режим «Смех в чате»: оценка тем выше, чем сильнее чат смеялся.

    Применяется к уже отобранным клипам, поэтому на то, какие клипы сохранятся, не влияет.
    """
    return int(round(min(max(0.6 * score + 40 * features.get("chat_laugh_max", 0.0), 0), 100)))


def new_confirmation(event: Event, metrics: dict) -> bool:
    """Реакция людей либо оживлённый разговор при живой картинке. Смех не обязателен."""
    if any(name in event.reasons for name in ("laugh", "shout", "chat_laugh", "chat_reaction")):
        return True
    moving = motion_level(metrics)
    loud_talk = event.features.get("voice_mean", 0.0) >= 0.35 and moving >= 0.5
    long_talk = metrics.get("speech", 0.0) >= 0.5 and moving >= 0.8
    return loud_talk or long_talk


def rescore(events: list[Event], series: tuple, duration: float) -> list[Event]:
    """series: (громкость, повышенный голос, речь, движение) на общей сетке."""
    result = []
    for event in events:
        start, end = event.start - WINDOW_BEFORE, event.end + WINDOW_AFTER
        missing = max(WINDOW_MIN - (end - start), 0.0) / 2
        metrics = clip_metrics(max(start - missing, 0.0), min(end + missing, duration), *series)
        result.append(replace(
            event, score=new_score(event.features, metrics),
            approved=new_confirmation(event, metrics),
        ))
    return result
