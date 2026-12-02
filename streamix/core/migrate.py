"""Перенос данных из запуска через Python из Microsoft Store в обычную AppData.

Python из Store прячет AppData в папке своего пакета, а собранный exe её не видит.
Копируется только то, чего в новом месте ещё нет; оригиналы не меняются.
"""

import logging
import os
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path

from streamix.core.constants import APP_DIR_NAME
from streamix.core.paths import AppPaths

log = logging.getLogger(__name__)


def store_python_caches(local_app_data: Path) -> list[Path]:
    """Папки LocalCache установленных версий Python из Store, свежие данные первыми."""
    found = [
        cache for cache in local_app_data.glob("Packages/PythonSoftwareFoundation.Python.*/LocalCache")
        if (cache / "Local" / APP_DIR_NAME / "library.db").is_file()
    ]
    return sorted(
        found, key=lambda c: (c / "Local" / APP_DIR_NAME / "library.db").stat().st_mtime,
        reverse=True,
    )


def migrate_from_store(paths: AppPaths, local_app_data: Path | None = None) -> list[str]:
    """Возвращает имена перенесённых файлов."""
    if paths.database_file.exists():
        return []
    local_app_data = local_app_data or Path(os.environ.get("LOCALAPPDATA", ""))
    caches = store_python_caches(local_app_data)
    if not caches:
        return []
    paths.ensure()
    copied = []
    config = caches[0] / "Roaming" / APP_DIR_NAME
    for name in ("settings.json", "presets.json"):
        source, target = config / name, paths.config_dir / name
        if source.is_file() and not target.exists():
            shutil.copy2(source, target)
            copied.append(name)
    # Через backup, а не копированием файла: часть записей может быть ещё в журнале WAL.
    source = caches[0] / "Local" / APP_DIR_NAME / "library.db"
    temporary = paths.database_file.with_suffix(".migrating")
    temporary.unlink(missing_ok=True)
    with closing(sqlite3.connect(source)) as old, closing(sqlite3.connect(temporary)) as new:
        old.backup(new)
    os.replace(temporary, paths.database_file)
    copied.append("library.db")
    return copied
