"""Группировка отрезков в события и выбор границ клипов."""

from dataclasses import dataclass, field

import numpy as np

from streamix.analysis import HOP
from streamix.detection.scoring import fit, timeline

ACTIVE = 25          # с этой оценки отрезок считается частью события
MERGE_GAP = 3.0      # события ближе этого — одно событие
CLIPS_PER_HOUR = 20
REASON_LEVEL = 0.35  # с такой силы сигнал считается причиной выбора
# Сигналы, говорящие о реакции людей. Громкость и движение сами по себе клип не подтверждают:
# обычный разговор чуть громче среднего иначе попадал в клипы.
EVIDENCE = ("laugh", "shout", "chat_laugh", "chat_reaction", "chat_activity")
REASON_LABELS = {
    "manual": "вырезан вручную",
    "laugh": "смех", "shout": "крик", "chat_laugh": "смех в чате",
    "chat_reaction": "реакции чата", "chat_activity": "всплеск чата",
    "voice": "громкая реакция", "surprise": "резкий звук", "video": "картинка",
}


def confirmed(event: "Event") -> bool:
    if event.approved is not None:
        return event.approved
    return any(name in EVIDENCE for name in event.reasons)


def reasons_from_features(features: dict[str, float]) -> list[str]:
    """Причины выбора уже сохранённого клипа, по-русски."""
    return [label for name, label in REASON_LABELS.items()
            if features.get(f"{name}_max", 0.0) >= REASON_LEVEL]


@dataclass(frozen=True)
class Event:
    start: float
    end: float
    peak: float
    score: int
    reasons: tuple[str, ...]
    # Значения сигналов во время события: по ним учится калибровка.
    features: dict[str, float] = field(default_factory=dict, compare=False)
    approved: bool | None = None  # решение другой формулы; None — обычное правило
    base_score: int | None = None  # оценка до формулы чата, если она уже применена


@dataclass(frozen=True)
class Clip:
    start: float
    end: float
    event: Event


def _features(signals: dict[str, np.ndarray], length: int, first: int, last: int) -> dict:
    result = {}
    for name, values in signals.items():
        part = fit(values, length)[first:last + 1]
        result[f"{name}_max"] = round(float(part.max()), 3)
        result[f"{name}_mean"] = round(float(part.mean()), 3)
    return result


def manual_event(
    signals: dict[str, np.ndarray], first: int, last: int,
    context: dict[str, np.ndarray] | None = None,
) -> Event:
    """Момент, который отметил пользователь: берётся самое яркое место отрезка [first, last]."""
    scores = timeline(signals)
    first = max(min(first, len(scores) - 1), 0)
    last = max(min(last, len(scores) - 1), first)
    peak = first + int(np.argmax(scores[first:last + 1]))
    low, high = max(peak - int(2 / HOP), first), min(peak + int(3 / HOP), last)
    features = _features({**signals, **(context or {})}, len(scores), low, high)
    features["manual_max"] = 1.0
    reasons = ("manual",) + tuple(
        name for name, values in signals.items()
        if fit(values, len(scores))[low:high + 1].max() >= REASON_LEVEL
    )
    return Event(low * HOP, (high + 1) * HOP, peak * HOP, int(round(scores[peak])), reasons,
                 features)


def find_events(
    signals: dict[str, np.ndarray], context: dict[str, np.ndarray] | None = None,
) -> list[Event]:
    """context — сигналы, которые запоминаются, но в оценке не участвуют."""
    scores = timeline(signals)
    groups: list[list[int]] = []
    for index in np.flatnonzero(scores >= ACTIVE):
        if groups and (index - groups[-1][-1]) * HOP <= MERGE_GAP:
            groups[-1].append(int(index))
        else:
            groups.append([int(index)])
    events = []
    for group in groups:
        first, last = group[0], group[-1]
        peak = first + int(np.argmax(scores[first:last + 1]))
        # Затянувшаяся реакция интереснее одиночного всплеска: до +10 баллов.
        bonus = min(len(group) * HOP, 5.0) * 2
        reasons = tuple(
            name for name, values in signals.items()
            if fit(values, len(scores))[first:last + 1].max() >= REASON_LEVEL
        )
        events.append(Event(
            first * HOP, (last + 1) * HOP, peak * HOP,
            int(round(min(scores[peak] + bonus, 100))), reasons,
            _features({**signals, **(context or {})}, len(scores), first, last),
        ))
    return events


def _quiet_point(loudness: np.ndarray, time: float, low: float, high: float) -> float:
    """Самое тихое место в [low, high], чтобы не обрывать фразу; иначе time."""
    first = max(int(np.ceil(low / HOP)), 0)
    last = min(int(high / HOP), len(loudness) - 1)
    if last < first:
        return time
    return (first + int(np.argmin(loudness[first:last + 1]))) * HOP


def clip_bounds(
    event: Event, loudness: np.ndarray, duration: float,
    minimum: float, maximum: float, pre: float, post: float,
) -> tuple[float, float]:
    start, end = event.start - pre, event.end + post
    if end - start < minimum:
        missing = minimum - (end - start)
        start, end = start - missing * 0.6, end + missing * 0.4
    if end - start > maximum:
        # Длинное событие: пик ставим ближе к концу, чтобы был понятен контекст.
        start = min(max(event.peak - maximum * 0.6, start), end - maximum)
        end = start + maximum
    # Сдвиг внутрь видео с сохранением длины.
    if start < 0:
        start, end = 0.0, end - start
    if end > duration:
        start, end = max(start - (end - duration), 0.0), duration
    if len(loudness):
        if start > 0:
            latest = min(start + 1.5, event.start, end - minimum)
            start = _quiet_point(loudness, start, start - 1.5, latest)
        if end < duration:
            earliest = max(end - 1.5, event.peak + 1, start + minimum)
            end = _quiet_point(loudness, end, earliest, end + 1.5)
    return round(max(start, 0.0), 2), round(min(end, duration, max(start, 0.0) + maximum + 3), 2)


def plan_clips(
    events: list[Event], loudness: np.ndarray, duration: float, threshold: int,
    minimum: float, maximum: float, pre: float, post: float,
    require_evidence: bool = False,
) -> list[Clip]:
    """Лучшие события выше порога без пересекающихся клипов, по порядку времени."""
    limit = max(int(np.ceil(duration / 3600 * CLIPS_PER_HOUR)), 1)
    chosen: list[Clip] = []
    for event in sorted(events, key=lambda e: (-e.score, e.start)):
        if event.score < threshold or len(chosen) >= limit:
            continue
        if require_evidence and not confirmed(event):
            continue
        start, end = clip_bounds(event, loudness, duration, minimum, maximum, pre, post)
        duplicate = any(
            min(end, other.end) - max(start, other.start) > 0.3 * min(end - start,
                                                                     other.end - other.start)
            or other.start <= event.peak <= other.end
            for other in chosen
        )
        if not duplicate:
            chosen.append(Clip(start, end, event))
    return sorted(chosen, key=lambda c: c.start)
