"""Что можно безопасно удалить из папки сохранения. Без интерфейса.

Всё ищется только в служебных подпапках и Lists/Manual внутри папки сохранения,
поэтому исходные видео пользователя сюда не попадают.
"""

import os
from collections.abc import Iterable
from datetime import date, timedelta
from pathlib import Path

from streamix.clips.exporter import THUMBNAIL_DIR
from streamix.core.constants import LISTS_DIR_NAME
from streamix.live import BUFFER_DIR, SOURCES_DIR

MANUAL_DIR_NAME = "Manual"


def _key(path) -> str:
    return os.path.normcase(os.path.abspath(path))


def _inside(path, folder: Path) -> bool:
    return _key(path).startswith(_key(folder) + os.sep)


def _files(folder: Path, pattern: str = "*") -> list[Path]:
    return [p for p in folder.rglob(pattern) if p.is_file()] if folder.is_dir() else []


def total_size(paths: Iterable[Path]) -> int:
    total = 0
    for path in paths:
        try:
            total += path.stat().st_size
        except OSError:
            pass
    return total


def find_cache(library_root: str, clips: list) -> list[Path]:
    """Временные и никому не нужные файлы. clips — клипы, файлы которых существуют."""
    if not library_root:
        return []
    root = Path(library_root)
    used = {_key(c[field]) for c in clips for field in ("source_path", "thumbnail_path") if c[field]}
    found = _files(root / BUFFER_DIR)
    for name in (SOURCES_DIR, THUMBNAIL_DIR):
        found += [p for p in _files(root / name) if _key(p) not in used]
    for name in (LISTS_DIR_NAME, MANUAL_DIR_NAME):
        found += _files(root / name, "*.part.mp4") + _files(root / name, "*.edit-*.mp4")
    return sorted(set(found))


def remove_cache(library_root: str, paths: list[Path]) -> tuple[int, int]:
    """Удаляет насовсем. Возвращает (удалено, не удалось)."""
    removed = failed = 0
    for path in paths:
        try:
            path.unlink()
            removed += 1
        except OSError:
            failed += 1
    buffers = Path(library_root) / BUFFER_DIR
    if buffers.is_dir():
        for folder in buffers.iterdir():
            try:
                folder.rmdir()  # только пустые
            except OSError:
                pass
    return removed, failed


def old_recordings(
    library_root: str, clips: list, older_than_days: int, today: date,
    include_clips: bool, include_sources: bool,
) -> list[Path]:
    """Клипы и/или исходники старше срока (0 — все). Эти файлы отправляются в корзину."""
    if not library_root:
        return []
    root = Path(library_root)
    limit = today - timedelta(days=older_than_days)

    def old(day: date) -> bool:
        return older_than_days == 0 or day < limit

    chosen = [c for c in clips if old(date.fromisoformat(c["stream_date"]))]
    kept = [c for c in clips if c not in chosen]
    found: set[Path] = set()
    if include_clips:
        found |= {Path(c["file_path"]) for c in chosen
                  if _inside(c["file_path"], root / LISTS_DIR_NAME)}
        found |= {p for p in _files(root / MANUAL_DIR_NAME, "*.mp4")
                  if old(date.fromtimestamp(p.stat().st_mtime))}
    if include_clips or include_sources:
        # Исходник, нужный остающемуся клипу, не трогаем.
        needed = {_key(c["source_path"]) for c in kept if c["source_path"]}
        found |= {
            Path(c["source_path"]) for c in chosen
            if c["source_owned"] and c["source_path"] and _key(c["source_path"]) not in needed
            and _inside(c["source_path"], root / SOURCES_DIR)
        }
    return sorted(p for p in found if p.is_file())
