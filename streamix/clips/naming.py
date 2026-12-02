"""Папки и имена: Lists/<стример>/<дата>/<стример>_<дата>_NNN.mp4."""

import re
from datetime import date, datetime
from pathlib import Path

from streamix.core.constants import LISTS_DIR_NAME

RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)),
            *(f"LPT{i}" for i in range(1, 10))}


def safe_name(text: str, fallback: str = "Local") -> str:
    """Имя, допустимое для папки Windows."""
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", text).strip(" .")[:40].strip(" .")
    if not name:
        return fallback
    return f"{name}_" if name.split(".")[0].upper() in RESERVED else name


def stream_date(path: Path) -> str:
    """Дата из начала имени файла (ГГГГММДД), иначе дата изменения файла."""
    match = re.match(r"(20\d{2})-?(\d{2})-?(\d{2})(?!\d)", path.stem)
    if match:
        try:
            return date(*map(int, match.groups())).isoformat()
        except ValueError:
            pass
    return datetime.fromtimestamp(path.stat().st_mtime).date().isoformat()


def clip_folder(library_root: str, streamer: str, day: str) -> Path:
    return Path(library_root) / LISTS_DIR_NAME / streamer / day
