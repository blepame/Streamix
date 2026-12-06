"""Подстройка оценки по ответам пользователя «Правдива? Да / Нет».

Небольшая логистическая регрессия по сигналам клипа. Применяется, только когда ответов
достаточно и на отложенных клипах она угадывает лучше, чем «всегда самый частый ответ».
"""

import logging
from dataclasses import dataclass, replace

import numpy as np

from streamix.detection.events import Event

log = logging.getLogger(__name__)

MIN_ANSWERS = 30
MIN_EACH = 8
FOLDS = 5

REASONS = {
    "not_funny": "Не смешно",
    "sound": "Звук не смешной (игра, музыка)",
    "silent": "Стример молчит",
    "ordinary": "Обычный игровой момент",
    "talk": "Обычный диалог, разговор",
    "too_short": "Клип слишком короткий",
    "too_long": "Клип слишком длинный",
    "cut_start": "Обрезано начало",
    "cut_end": "Обрезан конец",
    "duplicate": "Повтор другого клипа",
}
# Эти причины говорят о нарезке, а не о том, был ли момент интересным.
EDITING_REASONS = {"too_short", "too_long", "cut_start", "cut_end", "duplicate"}

SIGNALS = ("laugh", "shout", "voice", "surprise", "video",
           "chat_laugh", "chat_activity", "chat_reaction", "speech")
FEATURES = tuple(f"{name}_{kind}" for name in SIGNALS for kind in ("max", "mean"))


@dataclass(frozen=True)
class Answer:
    features: dict[str, float]
    liked: bool
    reasons: tuple[str, ...] = ()


def usable(answers: list[Answer]) -> list[Answer]:
    """Ответы, по которым можно учить выбор моментов."""
    return [
        a for a in answers
        if a.features and (a.liked or not a.reasons or set(a.reasons) - EDITING_REASONS)
    ]


def _matrix(features: list[dict[str, float]]) -> np.ndarray:
    return np.array([[1.0] + [f.get(name, 0.0) for name in FEATURES] for f in features])


def _fit(x: np.ndarray, y: np.ndarray) -> np.ndarray:
    # Равный вклад «да» и «нет», даже если одних ответов намного больше.
    balance = np.where(y == 1, 0.5 / max(y.mean(), 1e-9), 0.5 / max(1 - y.mean(), 1e-9))
    weights = np.zeros(x.shape[1])
    penalty = np.full(x.shape[1], 0.02)
    penalty[0] = 0.0
    for _ in range(1500):
        error = (_predict(x, weights) - y) * balance
        weights -= 0.5 * (x.T @ error / len(y) + penalty * weights)
    return weights


def _predict(x: np.ndarray, weights: np.ndarray) -> np.ndarray:
    return 1 / (1 + np.exp(-np.clip(x @ weights, -30, 30)))


def load_calibrator(database, streamer: str, per_streamer: bool) -> "Calibrator":
    """Своя подстройка стримера, если она включена и уже работает, иначе общая."""
    if per_streamer:
        own = Calibrator(database.answers(streamer))
        if own.weights is not None:
            return own
    return Calibrator(database.answers())


def describe(database, streamer: str = "") -> str:
    """Что сейчас действует; streamer задают, только когда включены отдельные настройки."""
    shared = Calibrator(database.answers()).state
    if not streamer:
        return shared
    own = Calibrator(database.answers(streamer))
    if own.weights is not None:
        return f"{streamer}, своя настройка. {own.state}"
    progress = own.state.replace(", оценка не меняется", "")
    return f"{streamer}, своей настройки пока нет. {progress} Действует общая. {shared}"


def brief(text: str) -> str:
    """Одна короткая фраза из describe() для шапки списка."""
    text = text.replace(
        ". Пока по ним не получается угадывать лучше случайного, оценка не меняется",
        ", на оценку пока не влияют",
    )
    first, _, rest = text.partition(". ")
    return first + "." if rest else first


class Calibrator:
    """Без обученных весов возвращает события без изменений."""

    def __init__(self, answers: list[Answer] = ()):
        data = usable(list(answers))
        self.answers = len(data)
        self.weights = None
        self.state = ""
        liked = sum(a.liked for a in data)
        if len(data) < MIN_ANSWERS or min(liked, len(data) - liked) < MIN_EACH:
            self.state = (
                f"Копим ответы: {len(data)} из {MIN_ANSWERS}, нужно хотя бы по {MIN_EACH} "
                f"«Да» и «Нет» (сейчас {liked} и {len(data) - liked})."
            )
            return
        x = _matrix([a.features for a in data])
        y = np.array([a.liked for a in data], dtype=float)
        order = np.random.default_rng(0).permutation(len(y))
        hits = []
        for fold in range(FOLDS):
            test = order[fold::FOLDS]
            train = np.setdiff1d(order, test)
            hits.extend((_predict(x[test], _fit(x[train], y[train])) >= 0.5) == y[test])
        accuracy, baseline = float(np.mean(hits)), max(y.mean(), 1 - y.mean())
        if accuracy <= baseline + 0.03:
            self.state = (
                f"Ответов: {len(data)}. Пока по ним не получается угадывать лучше случайного, "
                "оценка не меняется."
            )
            return
        self.weights = _fit(x, y)
        self.strength = min(len(data) / 200, 0.7)
        self.state = (
            f"Оценка подстраивается по {len(data)} ответам "
            f"(на проверке угадано {accuracy:.0%})."
        )

    def apply(self, events: list[Event]) -> list[Event]:
        if self.weights is None or not events:
            return events
        probability = _predict(_matrix([e.features for e in events]), self.weights)
        return [
            replace(e, score=int(round(e.score * (1 - self.strength) + 100 * p * self.strength)))
            for e, p in zip(events, probability)
        ]
