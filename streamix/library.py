"""Операции библиотеки: отбор, сортировка, статистика, переименование. Без интерфейса."""

import os
import re
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from streamix.core.constants import LISTS_DIR_NAME
from streamix.core.database import Database

SORTS = {
    "new": ("Сначала новые", lambda c: (c["stream_date"], c["created_at"], c["id"]), True),
    "old": ("Сначала старые", lambda c: (c["stream_date"], c["created_at"], c["id"]), False),
    "best": ("Оценка: по убыванию", lambda c: (c["score"], c["id"]), True),
    "worst": ("Оценка: по возрастанию", lambda c: (c["score"], c["id"]), False),
}


def select(
    clips: Iterable, streamer: str = "", day: str = "", category: str = "",
    text: str = "", sort: str = "new",
) -> list:
    """Пустое значение фильтра означает «все»."""
    text = text.strip().casefold()
    chosen = [
        c for c in clips
        if (not streamer or c["streamer"].casefold() == streamer.casefold())
        and (not day or c["stream_date"] == day)
        and (not category or c["category"] == category)
        and (not text or text in f"{c['title']} {c['streamer']} {c['stream_date']}".casefold())
    ]
    _title, key, reverse = SORTS[sort]
    return sorted(chosen, key=key, reverse=reverse)


def folders(clips: Iterable) -> dict[str, dict[str, int]]:
    """Стример → дата → число клипов; даты от новых к старым."""
    tree: dict[str, dict[str, int]] = {}
    for clip in clips:
        days = tree.setdefault(clip["streamer"], {})
        days[clip["stream_date"]] = days.get(clip["stream_date"], 0) + 1
    return {
        name: dict(sorted(tree[name].items(), reverse=True))
        for name in sorted(tree, key=str.casefold)
    }


@dataclass(frozen=True)
class Statistics:
    count: int = 0
    days: int = 0
    average_score: float = 0.0
    high: int = 0
    duration: float = 0.0
    size_bytes: int = 0
    liked: int = 0
    disliked: int = 0


def statistics(clips: list) -> Statistics:
    if not clips:
        return Statistics()
    return Statistics(
        count=len(clips),
        days=len({(c["streamer"], c["stream_date"]) for c in clips}),
        average_score=sum(c["score"] for c in clips) / len(clips),
        high=sum(c["category"] == "high" for c in clips),
        duration=sum(c["duration"] for c in clips),
        size_bytes=sum(c["size_bytes"] for c in clips),
        liked=sum(c["liked"] == 1 for c in clips),
        disliked=sum(c["liked"] == 0 for c in clips),
    )


def relink_moved(database: Database, library_root: str) -> int:
    """Находит клипы, переименованные или перемещённые в Проводнике внутри Lists.

    Совпадение — точный размер файла и ровно один подходящий файл и одна запись: при любой
    неоднозначности ничего не меняется. Возвращает число восстановленных клипов.
    """
    if not library_root:
        return 0
    rows = database.clip_files()
    missing: dict[int, list] = {}
    for row in rows:
        if row["size_bytes"] > 0 and not Path(row["file_path"].split("|")[0]).exists():
            # Записи с пометкой удаления не восстанавливаются: их имя уже занял другой клип.
            if "|" not in row["file_path"]:
                missing.setdefault(row["size_bytes"], []).append(row)
    folder = Path(library_root) / LISTS_DIR_NAME
    if not missing or not folder.is_dir():
        return 0
    known = {os.path.normcase(row["file_path"]) for row in rows}
    found: dict[int, list[Path]] = {}
    for path in folder.rglob("*.mp4"):
        if os.path.normcase(str(path)) in known or ".part." in path.name or ".edit-" in path.name:
            continue
        try:
            size = path.stat().st_size
        except OSError:
            continue
        if size in missing:
            found.setdefault(size, []).append(path)
    restored = 0
    for size, paths in found.items():
        if len(paths) == 1 and len(missing[size]) == 1:
            database.rename_clip(missing[size][0]["id"], paths[0].stem, str(paths[0]))
            restored += 1
    return restored


def rename(database: Database, clip_id: int, path: Path, title: str) -> Path:
    """Переименовывает файл и запись. ValueError с понятным текстом, если имя не подходит."""
    title = title.strip().strip(".").strip()
    if not title or len(title) > 120 or re.search(r'[<>:"/\\|?*\x00-\x1f]', title):
        raise ValueError('Имя не должно быть пустым и содержать символы < > : " / \\ | ? *')
    target = path.with_name(f"{title}.mp4")
    if target == path:
        return path
    if target.exists() and not target.samefile(path):
        raise ValueError("Файл с таким именем уже есть в этой папке.")
    os.rename(path, target)
    try:
        database.rename_clip(clip_id, title, str(target))
    except Exception:
        os.rename(target, path)  # база и файл не должны разойтись
        raise
    return target
