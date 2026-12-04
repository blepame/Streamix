"""Фоновая оценка новых клипов ИИ, пока функция включена в настройках.

Клипы сохраняются как обычно; оценка ИИ приходит позже. Если её нет (лимит, сеть, ошибка),
у клипа остаётся оценка программы.
"""

import json
import logging
import subprocess
import tempfile
import threading
from pathlib import Path

from PySide6.QtCore import QObject, Signal

from streamix.analysis import gemini
from streamix.core.database import Database
from streamix.core.environment import NO_WINDOW, find_tool
from streamix.core.settings import SettingsManager

log = logging.getLogger(__name__)

IDLE_SECONDS = 15
PAUSE_SECONDS = 5     # между клипами: на бесплатном тарифе 15 запросов в минуту
BUSY_SECONDS = 60
LIMIT_SECONDS = 3600  # дневной лимит обнуляется раз в сутки, чаще часа проверять незачем


class AiService(QObject):
    status = Signal(str)  # для страницы настроек
    scored = Signal()

    def __init__(self, database_path: Path, settings: SettingsManager):
        super().__init__()
        self.database_path = database_path
        self.settings = settings
        self._enabled = threading.Event()
        self._wake = threading.Event()
        self._closing = False
        self._thread: threading.Thread | None = None
        self._failed: set[int] = set()
        self._rejected = ""  # ключ, который Google не принял

    def set_enabled(self, on: bool) -> None:
        if on:
            self._rejected = ""
            self._enabled.set()
            if not self._thread:
                self._thread = threading.Thread(target=self._run, daemon=True)
                self._thread.start()
        else:
            self._enabled.clear()
            self.status.emit("")
        self._wake.set()

    def shutdown(self) -> None:
        self._closing = True
        self._wake.set()
        if self._thread:
            self._thread.join(5)  # поток фоновый: идущий запрос закрытие не держит

    def _run(self) -> None:
        while not self._closing:
            seconds = None
            if self._enabled.is_set():
                try:
                    seconds = self.step()
                except Exception:  # поток не должен умирать молча
                    log.exception("Оценка ИИ")
                    self.status.emit("Оценка ИИ прервана ошибкой, подробности в журнале.")
                    seconds = 300
            self._wake.wait(seconds)
            self._wake.clear()

    def step(self) -> float:
        """Оценивает один клип и возвращает, сколько ждать до следующего."""
        key = gemini.load_key(self.database_path.parent)
        if not key:
            self.status.emit("Вставьте ключ и нажмите «Сохранить ключ».")
            return IDLE_SECONDS
        if key == self._rejected:
            return IDLE_SECONDS
        database = Database(self.database_path)
        try:
            rows = [r for r in database.pending_ai(self.settings.current.ai_since)
                    if r["id"] not in self._failed]
            clip = next((r for r in rows if Path(r["file_path"]).is_file()), None)
            if clip is None:
                self.status.emit("Новые клипы оценены, жду следующие.")
                return IDLE_SECONDS
            self.status.emit(f"ИИ оценивает клипы, осталось: {len(rows)}")
            try:
                score = gemini.score_clip(
                    key, self._small_video(clip), json.loads(clip["chat"] or "[]")
                )
            except gemini.AiKeyError as error:
                self._rejected = key
                self.status.emit(str(error))
                return IDLE_SECONDS
            except (gemini.AiLimit, gemini.AiBusy) as error:
                log.warning("Оценка ИИ: %s", error)
                self.status.emit(str(error))
                return LIMIT_SECONDS if isinstance(error, gemini.AiLimit) else BUSY_SECONDS
            except (gemini.AiError, OSError, subprocess.SubprocessError) as error:
                log.warning("Клип %s не оценён ИИ: %s", clip["id"], error)
                self._failed.add(clip["id"])
                return PAUSE_SECONDS
            if self._enabled.is_set():
                database.set_ai_score(clip["id"], score)
        finally:
            database.close()
        self.scored.emit()
        return PAUSE_SECONDS

    def _small_video(self, clip) -> bytes:
        """Уменьшенная копия клипа: модели хватает, а отправляется в разы быстрее."""
        ffmpeg = find_tool("ffmpeg", self.settings.current.ffmpeg_dir)
        if not ffmpeg:
            raise gemini.AiError("не найден FFmpeg")
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "small.mp4"
            subprocess.run(
                [ffmpeg, "-y", "-v", "error", "-i", clip["file_path"],
                 "-vf", "scale=360:-2,fps=10", "-c:v", "libx264", "-preset", "veryfast",
                 "-crf", "30", "-c:a", "aac", "-ac", "1", "-b:a", "64k", str(target)],
                check=True, capture_output=True, timeout=300, creationflags=NO_WINDOW,
            )
            return target.read_bytes()
