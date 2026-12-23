"""Монтаж клипа: какие куски исходника и в каком порядке идут в клип. Без интерфейса.

Куски — пары (начало, конец) в секундах исходника, по возрастанию и без пересечений. Вырезанное
просто не входит ни в один кусок, поэтому исходный файл не меняется и всё можно вернуть.
"""

import json
import logging
import os
from pathlib import Path

log = logging.getLogger(__name__)

MIN_PIECE = 0.2   # кусок короче не имеет смысла
MIN_TOTAL = 1.0   # и клип короче тоже
HISTORY_LIMIT = 200

Segments = tuple[tuple[float, float], ...]


def clean(pairs, low: float, high: float) -> Segments:
    """Куски в пределах файла, по возрастанию, без пересечений и совсем коротких."""
    result: list[tuple[float, float]] = []
    for start, end in sorted((float(a), float(b)) for a, b in pairs):
        start = max(start, low, result[-1][1] if result else low)
        end = min(end, high)
        if end - start >= MIN_PIECE - 1e-6:
            result.append((round(start, 3), round(end, 3)))
    return tuple(result)


def length(segments: Segments) -> float:
    return sum(end - start for start, end in segments)


def source_time(segments: Segments, moment: float) -> tuple[int, float]:
    """(номер куска, время в исходнике) для времени на ленте клипа."""
    passed = 0.0
    for number, (start, end) in enumerate(segments):
        if moment < passed + end - start:
            return number, start + max(moment - passed, 0.0)
        passed += end - start
    return len(segments) - 1, segments[-1][1]


def clip_time(segments: Segments, source: float) -> float:
    """Время на ленте клипа для времени в исходнике; вырезанное — начало следующего куска."""
    passed = 0.0
    for start, end in segments:
        if source < end:
            return passed + max(source - start, 0.0)
        passed += end - start
    return passed


def split(segments: Segments, moment: float) -> Segments:
    """Разрез в этом месте ленты; слишком близко к краю куска — без изменений."""
    number, source = source_time(segments, moment)
    start, end = segments[number]
    if source - start < MIN_PIECE or end - source < MIN_PIECE:
        return segments
    source = round(source, 3)
    return segments[:number] + ((start, source), (source, end)) + segments[number + 1:]


def delete(segments: Segments, number: int) -> Segments:
    rest = segments[:number] + segments[number + 1:]
    return rest if length(rest) >= MIN_TOTAL else segments


def move_edge(segments: Segments, number: int, left: bool, value: float,
              low: float, high: float) -> Segments:
    """Подрезка или растягивание края куска: не дальше соседей и границ файла."""
    start, end = segments[number]
    if left:
        floor = segments[number - 1][1] if number else low
        start = min(max(value, floor), end - MIN_PIECE)
    else:
        ceiling = segments[number + 1][0] if number + 1 < len(segments) else high
        end = max(min(value, ceiling), start + MIN_PIECE)
    changed = segments[:number] + ((round(start, 3), round(end, 3)),) + segments[number + 1:]
    return changed if length(changed) >= MIN_TOTAL else segments


def subtract(segments: Segments, ranges) -> tuple[Segments, Segments]:
    """(что осталось, что вырезано), если убрать из кусков отрезки ranges."""
    kept: list[tuple[float, float]] = []
    removed: list[tuple[float, float]] = []
    for start, end in segments:
        position = start
        for a, b in sorted(ranges):
            a, b = max(a, position), min(b, end)
            if b - a < MIN_PIECE:
                continue
            if a - position < MIN_PIECE:  # не оставлять обрывков
                a = position
            if end - b < MIN_PIECE:
                b = end
            if a > position:
                kept.append((round(position, 3), round(a, 3)))
            removed.append((round(a, 3), round(b, 3)))
            position = b
        if end - position >= MIN_PIECE:
            kept.append((round(position, 3), round(end, 3)))
    if length(tuple(kept)) < MIN_TOTAL:
        return segments, ()
    return tuple(kept), tuple(removed)


def restore(segments: Segments, removed: Segments) -> Segments:
    """Возвращает вырезанное: оно склеивается с соседями, остальные разрезы остаются."""
    result = list(segments)
    for start, end in removed:
        # только соседи самого вырезанного: разрез на другом краю соседа остаётся
        near = [(a, b) for a, b in result if b >= start - 1e-3 and a <= end + 1e-3]
        for piece in near:
            result.remove(piece)
        result.append((min([start, *(a for a, _b in near)]), max([end, *(b for _a, b in near)])))
        result.sort()
    return tuple(result)


class History:
    """Состояния монтажа для «Отменить» и «Вернуть».

    Состояние — (куски, вырезанные паузы, слои дорожек).
    """

    def __init__(self, state: tuple[Segments, Segments]):
        self.state = state
        self._undo: list = []
        self._redo: list = []

    def do(self, state: tuple[Segments, Segments]) -> bool:
        if state == self.state:
            return False
        self._undo = (self._undo + [self.state])[-HISTORY_LIMIT:]
        self._redo.clear()
        self.state = state
        return True

    def amend(self, state) -> None:
        """Уточняет последнее действие: ползунок тянут, а «Отменить» возвращает разом."""
        self.state = state
        self._redo.clear()

    def undo(self) -> bool:
        if not self._undo:
            return False
        self._redo.append(self.state)
        self.state = self._undo.pop()
        return True

    def redo(self) -> bool:
        if not self._redo:
            return False
        self._undo.append(self.state)
        self.state = self._redo.pop()
        return True

    @property
    def can_undo(self) -> bool:
        return bool(self._undo)

    @property
    def can_redo(self) -> bool:
        return bool(self._redo)


# --- проект на диске

def project_path(data_folder: Path, clip_id: int) -> Path:
    return data_folder / "projects" / f"{clip_id}.json"


def save_project(path: Path, project: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(project, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(temporary, path)


def load_project(path: Path, source: str, base: tuple[float, float]) -> dict | None:
    """Сохранённый проект, если он от того же исходника и клип с тех пор не меняли иначе."""
    try:
        project = json.loads(path.read_text(encoding="utf-8"))
        same = project["source"] == source and all(
            abs(a - b) < 0.01 for a, b in zip(project["base"], base, strict=True))
        return project if same else None
    except FileNotFoundError:
        return None
    except (OSError, ValueError, KeyError, TypeError) as error:
        log.warning("Проект монтажа не прочитан: %s", error)
        return None
