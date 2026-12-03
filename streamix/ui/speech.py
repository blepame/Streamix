"""Фоновая расшифровка речи клипов, пока функция включена в настройках."""

import json
import logging
import threading
from pathlib import Path

from PySide6.QtCore import QObject, Signal

from streamix.analysis import speech
from streamix.core.database import Database
from streamix.core.environment import find_tool
from streamix.core.settings import SettingsManager

log = logging.getLogger(__name__)

IDLE_SECONDS = 15


class SpeechService(QObject):
    status = Signal(str)  # для страницы настроек
    transcribed = Signal()

    def __init__(self, database_path: Path, settings: SettingsManager):
        super().__init__()
        self.database_path = database_path
        self.settings = settings
        self.folder = speech.model_folder(database_path.parent)
        self._enabled = threading.Event()
        self._wake = threading.Event()
        self._cancel = threading.Event()  # прерывает скачивание
        self._closing = False
        self._thread: threading.Thread | None = None

    def set_enabled(self, on: bool) -> None:
        if on:
            self._cancel.clear()
            self._enabled.set()
            if not self._thread:
                self._thread = threading.Thread(target=self._run, daemon=True)
                self._thread.start()
        else:
            self._enabled.clear()
            self._cancel.set()
            self.status.emit("")
        self._wake.set()

    def shutdown(self) -> None:
        self._closing = True
        self._cancel.set()
        self._wake.set()
        if self._thread:
            self._thread.join(60)

    def _wait(self, seconds: float | None = None) -> None:
        self._wake.wait(seconds)
        self._wake.clear()

    def _run(self) -> None:
        transcriber, failed = None, set()
        while not self._closing:
            if not self._enabled.is_set():
                transcriber = None  # освобождает память
                self._wait()
                continue
            try:
                if transcriber is None:
                    if not self._prepare():
                        continue
                    transcriber = speech.Transcriber(self.folder)
                if not self._next(transcriber, failed):
                    self._wait(IDLE_SECONDS)
            except Exception as error:  # поток не должен умирать молча
                log.exception("Расшифровка речи")
                self.status.emit(f"Расшифровка остановлена: {error}")
                self._wait(300)

    def _prepare(self) -> bool:
        if speech.is_ready(self.folder):
            return True
        shown = [-1]

        def progress(part: float) -> None:
            if int(part * 100) != shown[0]:
                shown[0] = int(part * 100)
                self.status.emit(f"Скачиваю модель речи: {shown[0]}%")

        self.status.emit("Скачиваю модель речи…")
        return speech.download(self.folder, self._cancel, progress)

    def _next(self, transcriber, failed: set) -> bool:
        """Расшифровывает один клип; False, если расшифровывать нечего."""
        database = Database(self.database_path)
        try:
            rows = [r for r in database.pending_transcripts() if r["id"] not in failed]
            clip = next((r for r in rows if Path(r["file_path"]).is_file()), None)
            if clip is None:
                self.status.emit("Модель готова, все клипы расшифрованы.")
                return False
            self.status.emit(f"Расшифровываю клипы, осталось: {len(rows)}")
            ffmpeg = find_tool("ffmpeg", self.settings.current.ffmpeg_dir)
            if not ffmpeg:
                raise speech.SpeechError("не найден FFmpeg")
            try:
                database.set_transcript(clip["id"], transcriber.text(self._audio(ffmpeg, clip)))
            except Exception:
                log.exception("Не расшифрован клип %s", clip["id"])
                failed.add(clip["id"])
                return True
        finally:
            database.close()
        self.transcribed.emit()
        return True

    @staticmethod
    def _audio(ffmpeg: str, clip):
        """В клип с баннером попала бы речь из рекламы: тогда берётся исходный фрагмент."""
        source = clip["source_path"]
        if json.loads(clip["banner_info"] or "null") and source and Path(source).is_file():
            return speech.read_audio(
                ffmpeg, Path(source), clip["source_start"] or 0.0, clip["source_duration"]
            )
        return speech.read_audio(ffmpeg, Path(clip["file_path"]))
