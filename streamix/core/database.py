"""SQLite: сведения о клипах. Сами видео лежат в файлах."""

import json
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from streamix.core.constants import interest_category
from streamix.detection.calibration import Answer

# Каждый элемент — одна версия схемы. Старые элементы не меняются, новые добавляются в конец.
MIGRATIONS = (
    """
    CREATE TABLE streamers (
        id   INTEGER PRIMARY KEY,
        name TEXT NOT NULL UNIQUE COLLATE NOCASE
    );
    CREATE TABLE clips (
        id             INTEGER PRIMARY KEY,
        streamer_id    INTEGER NOT NULL REFERENCES streamers(id),
        title          TEXT NOT NULL,
        file_path      TEXT NOT NULL UNIQUE,
        thumbnail_path TEXT,
        stream_date    TEXT NOT NULL,
        duration       REAL NOT NULL,
        size_bytes     INTEGER NOT NULL,
        score          INTEGER NOT NULL CHECK (score BETWEEN 0 AND 100),
        category       TEXT NOT NULL,
        event_start    REAL NOT NULL,
        event_end      REAL NOT NULL,
        preset_name    TEXT,
        banner_info    TEXT,
        created_at     TEXT NOT NULL DEFAULT (datetime('now'))
    );
    CREATE INDEX clips_by_streamer ON clips(streamer_id, stream_date);
    CREATE INDEX clips_by_score ON clips(score);
    """,
    """
    ALTER TABLE clips ADD COLUMN features TEXT;
    ALTER TABLE clips ADD COLUMN liked INTEGER;
    ALTER TABLE clips ADD COLUMN reasons TEXT;
    """,
    """
    ALTER TABLE clips ADD COLUMN source_path TEXT;
    ALTER TABLE clips ADD COLUMN source_start REAL;
    ALTER TABLE clips ADD COLUMN source_duration REAL;
    ALTER TABLE clips ADD COLUMN source_owned INTEGER;
    ALTER TABLE clips ADD COLUMN preset_json TEXT;
    """,
    """
    ALTER TABLE clips ADD COLUMN metrics TEXT;
    ALTER TABLE clips ADD COLUMN chat TEXT;
    """,
    """
    ALTER TABLE clips ADD COLUMN transcript TEXT;
    """,
    """
    ALTER TABLE clips ADD COLUMN ai_score INTEGER;
    ALTER TABLE clips ADD COLUMN base_score INTEGER;
    """,
)


@dataclass(frozen=True)
class NewClip:
    streamer: str
    title: str
    file_path: str
    stream_date: str  # ГГГГ-ММ-ДД
    duration: float
    size_bytes: int
    score: int
    event_start: float
    event_end: float
    thumbnail_path: str | None = None
    preset_name: str | None = None
    banner_info: dict | None = None
    features: dict | None = None
    # Горизонтальный фрагмент для редактора; owned — файл создан программой.
    source_path: str | None = None
    source_start: float = 0.0
    source_duration: float = 0.0
    source_owned: bool = False
    preset_json: str | None = None
    metrics: dict | None = None  # числа по всему клипу
    chat: list | None = None     # лента чата без ников: [секунда, текст]


class Database:
    """Соединение принадлежит одному потоку (UI). Фоновые задачи открывают своё."""

    def __init__(self, path: Path):
        self.path = path
        self._connection = sqlite3.connect(path, timeout=10)
        self._connection.row_factory = sqlite3.Row
        self._connection.execute("PRAGMA foreign_keys = ON")
        self._connection.execute("PRAGMA journal_mode = WAL")
        self._migrate()

    def _migrate(self) -> None:
        version = self.schema_version
        if version > len(MIGRATIONS):
            raise RuntimeError("База создана более новой версией приложения.")
        for number, script in enumerate(MIGRATIONS[version:], start=version + 1):
            try:
                self._connection.executescript(
                    f"BEGIN; {script} PRAGMA user_version = {number}; COMMIT;"
                )
            except sqlite3.Error:
                self._connection.rollback()
                raise

    @property
    def schema_version(self) -> int:
        return self._connection.execute("PRAGMA user_version").fetchone()[0]

    @staticmethod
    def _release_path(executor, file_path: str, keep: int = 0) -> None:
        """Освобождает путь, занятый записью об удалённом клипе.

        Запись не стирается: в ней ответ пользователя и сигналы для обучения. Путь получает
        пометку, которой не соответствует ни один файл.
        """
        executor.execute(
            "UPDATE clips SET file_path = file_path || '|deleted-' || id "
            "WHERE file_path = ? AND id != ?",
            (file_path, keep),
        )

    def add_clip(self, clip: NewClip) -> int:
        with self._connection, closing(self._connection.cursor()) as cursor:
            cursor.execute("INSERT OR IGNORE INTO streamers(name) VALUES (?)", (clip.streamer,))
            streamer_id = cursor.execute(
                "SELECT id FROM streamers WHERE name = ?", (clip.streamer,)
            ).fetchone()[0]
            self._release_path(cursor, clip.file_path)
            banner = None
            if clip.banner_info is not None:
                banner = json.dumps(clip.banner_info, ensure_ascii=False)
            cursor.execute(
                """INSERT INTO clips(streamer_id, title, file_path, thumbnail_path, stream_date,
                       duration, size_bytes, score, category, event_start, event_end,
                       preset_name, banner_info, features,
                       source_path, source_start, source_duration, source_owned, preset_json,
                       metrics, chat)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    streamer_id, clip.title, clip.file_path, clip.thumbnail_path,
                    clip.stream_date, clip.duration, clip.size_bytes, clip.score,
                    interest_category(clip.score), clip.event_start, clip.event_end,
                    clip.preset_name, banner,
                    json.dumps(clip.features) if clip.features else None,
                    clip.source_path, clip.source_start, clip.source_duration,
                    int(clip.source_owned), clip.preset_json,
                    json.dumps(clip.metrics) if clip.metrics else None,
                    json.dumps(clip.chat, ensure_ascii=False) if clip.chat else None,
                ),
            )
            return cursor.lastrowid

    def clip_count(self) -> int:
        return self._connection.execute("SELECT COUNT(*) FROM clips").fetchone()[0]

    def recent_clips(self, limit: int = 10) -> list[sqlite3.Row]:
        return self._connection.execute(
            """SELECT clips.*, streamers.name AS streamer FROM clips
               JOIN streamers ON streamers.id = clips.streamer_id
               ORDER BY clips.created_at DESC, clips.id DESC LIMIT ?""",
            (limit,),
        ).fetchall()

    def copy_clip(
        self, source: str, target: str, duration: float, size_bytes: int,
        banner_info: dict | None, thumbnail_path: str | None,
    ) -> int:
        """Запись для копии клипа. Ответ пользователя не копируется, чтобы не учитываться дважды."""
        with self._connection:
            self._release_path(self._connection, target)
            return self._connection.execute(
                """INSERT INTO clips(streamer_id, title, file_path, thumbnail_path, stream_date,
                       duration, size_bytes, score, category, event_start, event_end,
                       preset_name, banner_info, source_path, source_start, source_duration,
                       source_owned, preset_json, metrics, chat)
                   SELECT streamer_id, ?, ?, ?, stream_date, ?, ?, score, category, event_start,
                       event_end, preset_name, ?, source_path, source_start, source_duration,
                       source_owned, preset_json, metrics, chat FROM clips WHERE file_path = ?""",
                (Path(target).stem, target, thumbnail_path, duration, size_bytes,
                 json.dumps(banner_info, ensure_ascii=False), source),
            ).lastrowid

    def existing_clips(self) -> list[sqlite3.Row]:
        """Клипы, файлы которых ещё на диске, сначала новые."""
        return [row for row in self.recent_clips(100_000) if Path(row["file_path"]).exists()]

    def rename_clip(self, clip_id: int, title: str, file_path: str) -> None:
        with self._connection:
            self._release_path(self._connection, file_path, keep=clip_id)
            self._connection.execute(
                "UPDATE clips SET title = ?, file_path = ? WHERE id = ?", (title, file_path, clip_id)
            )

    def get_clip(self, clip_id: int) -> sqlite3.Row | None:
        return self._connection.execute(
            """SELECT clips.*, streamers.name AS streamer FROM clips
               JOIN streamers ON streamers.id = clips.streamer_id WHERE clips.id = ?""",
            (clip_id,),
        ).fetchone()

    def update_render(
        self, clip_id: int, duration: float, size_bytes: int, preset_name: str,
        preset_json: str, banner_info: dict | None, thumbnail_path: str | None,
        source_start: float | None = None, source_duration: float | None = None,
    ) -> None:
        """Клип пересобран в редакторе. Оценка и ответ пользователя не меняются."""
        with self._connection:
            self._connection.execute(
                """UPDATE clips SET duration = ?, size_bytes = ?, preset_name = ?,
                       preset_json = ?, banner_info = ?, transcript = NULL,
                       thumbnail_path = COALESCE(?, thumbnail_path),
                       source_start = COALESCE(?, source_start),
                       source_duration = COALESCE(?, source_duration) WHERE id = ?""",
                (duration, size_bytes, preset_name, preset_json,
                 json.dumps(banner_info, ensure_ascii=False), thumbnail_path,
                 source_start, source_duration, clip_id),
            )

    def report_rows(self) -> list[sqlite3.Row]:
        """Все клипы для отчёта, включая те, чьи файлы уже удалены."""
        return self._connection.execute(
            """SELECT streamers.name AS streamer, created_at, score, duration, liked, reasons,
                   features, metrics, chat, transcript,
                   ai_score, base_score FROM clips JOIN streamers ON streamers.id = streamer_id
               ORDER BY clips.id"""
        ).fetchall()

    def pending_transcripts(self) -> list[sqlite3.Row]:
        """Клипы без расшифровки, сначала новые. Пустая расшифровка значит «речи нет»."""
        return self._connection.execute(
            """SELECT id, file_path, banner_info, source_path, source_start, source_duration
               FROM clips WHERE transcript IS NULL ORDER BY id DESC"""
        ).fetchall()

    def set_transcript(self, clip_id: int, text: str) -> None:
        with self._connection:
            self._connection.execute(
                "UPDATE clips SET transcript = ? WHERE id = ?", (text, clip_id)
            )

    def pending_ai(self, since: str) -> list[sqlite3.Row]:
        """Клипы без оценки ИИ, созданные после включения функции, сначала новые."""
        return self._connection.execute(
            """SELECT id, file_path, chat, source_path, source_start, source_duration FROM clips
               WHERE ai_score IS NULL AND ? != '' AND created_at >= ? ORDER BY id DESC""",
            (since, since),
        ).fetchall()

    def set_ai_score(self, clip_id: int, ai_score: int) -> None:
        """Итоговая оценка — среднее между оценкой программы и ИИ."""
        with self._connection:
            row = self._connection.execute(
                "SELECT score, base_score FROM clips WHERE id = ?", (clip_id,)
            ).fetchone()
            if row is None:
                return
            base = row["score"] if row["base_score"] is None else row["base_score"]
            score = (base + ai_score + 1) // 2
            self._connection.execute(
                """UPDATE clips SET ai_score = ?, base_score = ?, score = ?, category = ?
                   WHERE id = ?""",
                (ai_score, base, score, interest_category(score), clip_id),
            )

    def clip_files(self) -> list[sqlite3.Row]:
        return self._connection.execute("SELECT id, file_path, size_bytes FROM clips").fetchall()

    def set_feedback(self, clip_id: int, liked: bool, reasons: tuple[str, ...] = ()) -> None:
        with self._connection:
            self._connection.execute(
                "UPDATE clips SET liked = ?, reasons = ? WHERE id = ?",
                (int(liked), json.dumps(list(reasons)), clip_id),
            )

    def feedback(self, clip_id: int) -> tuple[bool | None, tuple[str, ...]]:
        row = self._connection.execute(
            "SELECT liked, reasons FROM clips WHERE id = ?", (clip_id,)
        ).fetchone()
        if row is None or row["liked"] is None:
            return None, ()
        return bool(row["liked"]), tuple(json.loads(row["reasons"] or "[]"))

    def ratings(self) -> dict[int, tuple[int, str]]:
        """Клип → (ответ, причины) для всех оценённых."""
        return {
            row["id"]: (row["liked"], row["reasons"]) for row in self._connection.execute(
                "SELECT id, liked, reasons FROM clips WHERE liked IS NOT NULL"
            )
        }

    def answers(self, streamer: str = "") -> list[Answer]:
        """Все ответы или только по клипам одного стримера."""
        rows = self._connection.execute(
            """SELECT features, liked, reasons FROM clips
               JOIN streamers ON streamers.id = clips.streamer_id
               WHERE liked IS NOT NULL AND (? = '' OR streamers.name = ?) ORDER BY clips.id""",
            (streamer, streamer),
        )
        return [
            Answer(json.loads(row["features"] or "{}"), bool(row["liked"]),
                   tuple(json.loads(row["reasons"] or "[]")))
            for row in rows
        ]

    def close(self) -> None:
        self._connection.close()
