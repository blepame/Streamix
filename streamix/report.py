"""Отчёт для разбора ошибок отбора: оценки, сигналы и журнал без личных данных.

Видео, названия файлов, пути, ники стримеров и имя пользователя в отчёт не попадают.
Если включена расшифровка речи, в отчёт попадает текст: в нём могут остаться имена.
"""

import json
import re
import zipfile
from pathlib import Path

from streamix import __version__
from streamix.core.database import Database
from streamix.core.settings import Settings

LOG_LINES = 600
_URL = re.compile(r"https?://\S+|(?:www\.)?twitch\.tv/\S+", re.IGNORECASE)
# Всё от буквы диска до конца строки или кавычки: пути бывают с пробелами.
_PATH = re.compile(r"(?:[A-Za-z]:[\\/]|\\\\)[^\n\"']*")
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+")
SETTING_NAMES = (
    "interest_threshold", "clip_min_seconds", "clip_max_seconds", "pre_roll_seconds",
    "post_roll_seconds", "encoder", "require_evidence", "scoring_mode",
    "per_streamer", "speech_text", "ai_review",
)


def scrub(text: str, names: list[str]) -> str:
    text = _EMAIL.sub("<почта>", _PATH.sub("<путь>", _URL.sub("<ссылка>", text)))
    for name in sorted({n for n in names if len(n) >= 3}, key=len, reverse=True):
        text = re.sub(re.escape(name), "<имя>", text, flags=re.IGNORECASE)
    return text


def build_report(
    database: Database, settings: Settings, log_file: Path, target: Path,
    user_name: str | None = None, include_chat: bool = False,
) -> int:
    """Пишет zip и возвращает число клипов в нём."""
    rows = database.report_rows()
    numbers: dict[str, int] = {}
    clips = []
    for row in rows:
        clips.append({
            "streamer": numbers.setdefault(row["streamer"], len(numbers) + 1),
            "created_at": row["created_at"],
            "score": row["score"],
            "duration": round(row["duration"], 1),
            "liked": None if row["liked"] is None else bool(row["liked"]),
            "reasons": json.loads(row["reasons"] or "[]"),
            "features": json.loads(row["features"] or "{}"),
            "metrics": json.loads(row["metrics"] or "{}"),
        })
        if row["ai_score"] is not None:
            clips[-1]["ai_score"] = row["ai_score"]
            clips[-1]["base_score"] = row["base_score"]
        if include_chat:
            clips[-1]["chat"] = json.loads(row["chat"] or "[]")
        if settings.speech_text and row["transcript"] is not None:
            clips[-1]["transcript"] = row["transcript"]
    names = [*numbers, user_name or Path.home().name]
    for clip in clips:  # в сообщениях чата и в речи тоже могут быть ссылки и имена
        if "transcript" in clip:
            clip["transcript"] = scrub(clip["transcript"], names)
        clip_chat = [[moment, scrub(text, names)] for moment, text in clip.get("chat", [])]
        if include_chat:
            clip["chat"] = clip_chat
    try:
        lines = log_file.read_text(encoding="utf-8", errors="replace").splitlines()[-LOG_LINES:]
    except OSError:
        lines = []
    summary = {
        "version": __version__,
        "settings": {name: getattr(settings, name) for name in SETTING_NAMES},
        "clips": clips,
    }
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("ratings.json", json.dumps(summary, ensure_ascii=False, indent=1))
        archive.writestr("log.txt", scrub("\n".join(lines), names))
    return len(clips)
