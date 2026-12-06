"""Анализ прямой трансляции: сегменты → признаки → события → клипы."""

import json
import logging
import re
import shutil
import sqlite3
import subprocess
import threading
import time
from collections import deque
from collections.abc import Callable
from contextlib import AbstractContextManager, nullcontext
from dataclasses import asdict, dataclass, replace
from datetime import date
from pathlib import Path

import numpy as np

from streamix.analysis import HOP
from streamix.analysis.audio import extract_audio, signals_from_features
from streamix.analysis.chat import chat_signals
from streamix.analysis.sounds import SoundClassifier, SoundModelError
from streamix.analysis.video import extract_motion, signals_from_motion
from streamix.clips.presets import Preset
from streamix.clips.exporter import export_clip, free_name, make_thumbnail
from streamix.clips.frames import EVERY_SECONDS, SECOND_AFTER, save_frame
from streamix.clips.naming import clip_folder, safe_name
from streamix.core.database import Database, NewClip
from streamix.core.environment import NO_WINDOW, free_space_bytes
from streamix.core.settings import Settings
from streamix.detection.calibration import Calibrator, load_calibrator
from streamix.detection.formula import chat_score, clip_metrics, rescore
from streamix.detection.events import (
    CLIPS_PER_HOUR, Clip, Event, clip_bounds, confirmed, find_events, manual_event,
)
from streamix.media.probe import MediaError, probe
from streamix.pipeline import Look, SavedClip, refreshed
from streamix.sources.recorder import Recorder, Segment

log = logging.getLogger(__name__)

MAX_BROKEN = 6  # столько нечитаемых сегментов подряд — уже не случайный сбой
RELEARN_SECONDS = 300  # при отдельных настройках новые оценки подхватываются на ходу
HISTORY_SECONDS = 600   # по этому окну считается «обычный уровень»
KEEP_SECONDS = 180      # столько записи хранится на диске
WARMUP_SECONDS = 60     # раньше сравнивать не с чем
SETTLE_SECONDS = 8      # чат запаздывает: даём ему дойти, прежде чем оценивать
MIN_FREE_BYTES = 2 * 1024 ** 3
BUFFER_DIR = ".streamix_buffer"
CHAT_BEFORE, CHAT_AFTER, CHAT_LIMIT = 5.0, 12.0, 600  # лента чата вокруг клипа
MENTION = re.compile(r"@\w+")
MANUAL_TAIL = 2       # столько секунд после нажатия попадает в ручной клип
TRIM_MARGIN = 10      # запас исходника по краям: в редакторе клип можно удлинить
SOURCES_DIR = ".sources"
BURST_CLIPS = 3         # столько клипов можно сохранить подряд
RENDER_SLOTS = 2        # столько клипов кодируется одновременно, когда эфиров несколько
REPEAT_GAP = 5          # пик ближе к прошлому клипу — тот же момент


@dataclass(frozen=True)
class LiveStatus:
    recorded: float
    analyzed: float
    events: int
    clips: int
    audio: str
    video: str
    chat: str


@dataclass
class LiveReport:
    events: int = 0
    saved: int = 0
    stopped_by_user: bool = False
    message: str = ""


class ClipBudget:
    """Не больше CLIPS_PER_HOUR в среднем: запас восполняется по мере эфира."""

    def __init__(self):
        self.available = float(BURST_CLIPS)
        self._time = 0.0

    def take(self, now: float) -> bool:
        gained = max(now - self._time, 0.0) * CLIPS_PER_HOUR / 3600
        self.available = min(self.available + gained, BURST_CLIPS)
        self._time = max(now, self._time)
        if self.available < 1:
            return False
        self.available -= 1
        return True


class History:
    """Признаки последних минут на общей сетке; start — время первого отсчёта."""

    def __init__(self):
        self.first = 0
        self.loudness = np.zeros(0)
        self.voice = np.zeros(0)
        self.motion = np.zeros(0)
        self.sounds: list[dict[str, float]] = []
        self.mode = "classic"

    @property
    def start(self) -> float:
        return self.first * HOP

    def append(self, segment: Segment, loudness, voice, sounds, motion) -> None:
        count = int(round(segment.end / HOP)) - self.first - len(self.loudness)
        if count <= 0:
            return

        def fit(values, empty):
            values = list(values)[:count]
            return values + [values[-1] if values else empty] * (count - len(values))

        self.loudness = np.concatenate((self.loudness, fit(loudness, -100.0)))
        self.voice = np.concatenate((self.voice, fit(voice, 0.0)))
        self.motion = np.concatenate((self.motion, fit(motion, 0.0)))
        if sounds:
            self.sounds += fit(sounds, {"laugh": 0.0, "shout": 0.0, "speech": 0.0})
        extra = len(self.loudness) - int(HISTORY_SECONDS / HOP)
        if extra > 0:
            self.first += extra
            self.loudness, self.voice = self.loudness[extra:], self.voice[extra:]
            self.motion, self.sounds = self.motion[extra:], self.sounds[extra:]

    def signals(self, chat_messages) -> tuple[dict, dict]:
        """(сигналы для оценки, дополнительные) на сетке от self.start."""
        audio = signals_from_features(self.loudness, self.voice, self.sounds)
        chat = chat_signals(
            [replace(m, time=m.time - self.start) for m in chat_messages],
            len(self.loudness) * HOP,
        )
        return {
            "laugh": audio.laugh, "shout": audio.shout, "voice": audio.excitement,
            "surprise": audio.surprise, "video": signals_from_motion(self.motion).change,
            **chat,
        }, {"speech": audio.speech}

    def series(self) -> tuple:
        """(громкость, повышенный голос, речь, движение) от self.start."""
        audio = signals_from_features(self.loudness, self.voice, self.sounds)
        return self.loudness, audio.excitement, audio.speech, self.motion

    def metrics(self, start: float, end: float) -> dict:
        if not len(self.loudness):
            return {}
        return clip_metrics(start - self.start, end - self.start, *self.series())

    def _absolute(self, event: Event) -> Event:
        return replace(event, start=event.start + self.start, end=event.end + self.start,
                       peak=event.peak + self.start)

    def events(self, chat_messages) -> list[Event]:
        """События во времени всей записи."""
        if not len(self.loudness):
            return []
        signals, context = self.signals(chat_messages)
        events = find_events(signals, context=context)
        if self.mode == "new":
            events = rescore(events, self.series(), len(self.loudness) * HOP)
        return [self._absolute(e) for e in events]

    def marked(self, chat_messages, start: float, end: float) -> Event:
        """Описание отрезка, отмеченного пользователем."""
        signals, context = self.signals(chat_messages)
        first, last = (int((moment - self.start) / HOP) for moment in (start, end))
        return self._absolute(manual_event(signals, first, last - 1, context))


def join_segments(ffmpeg: str, segments: list[Segment], target: Path) -> None:
    listing = target.with_suffix(".txt")
    listing.write_text(
        "".join(f"file '{s.path.name}'\n" for s in segments), encoding="utf-8"
    )
    result = subprocess.run(
        [ffmpeg, "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(listing),
         "-c", "copy", str(target)],
        capture_output=True, timeout=120, creationflags=NO_WINDOW,
    )
    listing.unlink(missing_ok=True)
    if result.returncode:
        log.error("Склейка: %s", result.stderr.decode("utf-8", "replace"))
        raise MediaError("Не удалось собрать фрагмент из записи.")


def remove_stale_buffers(root: Path, age_seconds: float = 3600) -> None:
    """Удаляет папки записи, оставшиеся после аварийного закрытия."""
    try:
        for folder in root.iterdir():
            newest = max((p.stat().st_mtime for p in (folder, *folder.iterdir())), default=0)
            if time.time() - newest > age_seconds:
                shutil.rmtree(folder, ignore_errors=True)
    except OSError as error:
        log.warning("Старые буферы не удалены: %s", error)


class LiveSession:
    def __init__(
        self, ffmpeg: str, ffprobe: str, channel: str, settings: Settings, preset: Preset,
        database_path: Path, cancel: threading.Event,
        on_status: Callable[[LiveStatus], None], on_clip: Callable[[SavedClip], None],
        render_slots: AbstractContextManager | None = None,  # общая очередь нарезки
        look_source: Callable[[], tuple[Preset, Settings]] | None = None,
    ):
        self.ffmpeg, self.ffprobe = ffmpeg, ffprobe
        self.channel = safe_name(channel)
        self.settings = settings
        self.look = Look(preset, settings, ffprobe, look_source)
        self._settings_source = look_source
        self.database_path = database_path
        self.cancel = cancel
        self.on_status, self.on_clip = on_status, on_clip
        self.render_slots = render_slots or nullcontext()
        self.history = History()
        self.history.mode = settings.scoring_mode
        self._chat = None
        self.report = LiveReport()
        self._handled: list[tuple[float, float]] = []  # отрезки, уже ставшие клипами
        self._seen: list[tuple[float, float]] = []     # уже посчитанные события
        self._skipped: list[tuple[float, float]] = []  # не прошли по лимиту
        self._budget = ClipBudget()
        self._calibrator = Calibrator()
        self._learned_at = 0.0
        self._requests: deque[float] = deque()  # нажатия «Вырезать сейчас»
        self._marked: list[float] = []          # они же во времени записи
        self._broken = 0   # нечитаемых сегментов подряд
        self._removed = 0  # сегменты до этого номера уже удалены с диска
        self._frame_at = 0.0  # когда взять следующий кадр для «Пресетов»

    def request_manual(self) -> None:
        """Можно вызывать из другого потока."""
        self._requests.append(time.monotonic())

    def run(self, stream, chat) -> LiveReport:
        """Работает до остановки пользователем или конца трансляции."""
        buffer = Path(self.settings.library_root) / BUFFER_DIR / f"{self.channel}_{time.time_ns()}"
        buffer.mkdir(parents=True)
        remove_stale_buffers(buffer.parent)
        recorder = database = None
        try:
            try:
                classifier = SoundClassifier()
            except SoundModelError as error:
                log.warning("%s", error)
                classifier = None
                self.report.message = f"Смех и крик не распознавались. {error}"
            warning = self.look.current()[2]
            self.report.message = f"{self.report.message} {warning}".strip()
            database = Database(self.database_path)
            self._learn(database)
            recorder = Recorder(self.ffmpeg, stream, buffer)
            chat.start()
            self._chat = chat
            self._loop(recorder, chat, classifier, database)
        finally:
            if recorder:
                recorder.stop()
            else:
                stream.close()
            chat.stop()
            if database:
                database.close()
            shutil.rmtree(buffer, ignore_errors=True)
        return self.report

    def _learn(self, database) -> None:
        self._calibrator = load_calibrator(database, self.channel, self.settings.per_streamer)
        self._learned_at = time.monotonic()

    def _loop(self, recorder, chat, classifier, database) -> None:
        processed = 0
        analyzed = 0.0
        anchored = False
        while True:
            stopping = self.cancel.is_set()
            running = recorder.running
            segments = recorder.segments()
            if segments and not anchored:
                # Первый сегмент только что записан: сопоставляем время чата и видео.
                chat.origin = time.monotonic() - segments[-1].end
                anchored = True
            for segment in segments[processed:]:
                self._analyze_safely(segment, classifier)
                processed += 1
                analyzed = segment.end
                if self.cancel.is_set() and not stopping:
                    break
            if processed:
                self._remember_frame(segments[processed - 1], analyzed)
            final = stopping or not running
            while anchored and self._requests:
                self._marked.append(self._requests.popleft() - chat.origin)
            self._refresh_settings(database)
            # Ручные клипы идут первыми: автоматические не должны их повторить.
            # Только то, что ещё на диске: за сутки эфира сегментов набираются тысячи.
            kept = segments[self._removed:processed]
            self._make_manual(kept, analyzed, chat, database, final)
            self._make_clips(kept, analyzed, chat, database, final)
            self._cleanup(segments[:processed], analyzed)
            self.on_status(LiveStatus(
                recorded=segments[-1].end if segments else 0.0,
                analyzed=analyzed,
                events=self.report.events,
                clips=self.report.saved,
                audio="анализируется" if analyzed else "ожидание данных",
                video="анализируется" if analyzed else "ожидание данных",
                chat=f"подключён, сообщений: {chat.total}" if chat.connected else "подключение…",
            ))
            if final:
                self.report.stopped_by_user = stopping
                if not stopping:
                    self.report.message = (
                        recorder.failure or "Трансляция завершилась или поток прервался."
                    ) + (f" {self.report.message}" if self.report.message else "")
                return
            free = free_space_bytes(self.settings.library_root)
            if free is not None and free < MIN_FREE_BYTES:
                raise MediaError("На диске осталось меньше 2 ГБ, анализ остановлен.")
            self.cancel.wait(1.0)

    def _analyze(self, segment: Segment, classifier) -> None:
        idle = threading.Event()  # начатый сегмент дочитывается и после остановки
        info = probe(self.ffprobe, segment.path)
        loudness, voice, sounds = extract_audio(self.ffmpeg, info, idle, classifier=classifier)
        motion = extract_motion(self.ffmpeg, info, idle)
        self.history.append(segment, loudness, voice, sounds, motion)

    def _analyze_safely(self, segment: Segment, classifier) -> None:
        """Один нечитаемый кусок записи не должен останавливать эфир."""
        try:
            self._analyze(segment, classifier)
        except Exception:
            self._broken += 1
            if self._broken >= MAX_BROKEN:
                raise
            log.exception("Сегмент %s пропущен", segment.path.name)
            # На его месте тишина, чтобы время остальных не сдвинулось.
            silence = [{"laugh": 0.0, "shout": 0.0, "speech": 0.0}] if classifier else []
            self.history.append(segment, [-100.0], [0.0], silence, [0.0])
        else:
            self._broken = 0

    def _remember_frame(self, segment: Segment, analyzed: float) -> None:
        if analyzed < self._frame_at or not segment.path.exists():
            return
        self._frame_at = analyzed + (EVERY_SECONDS if self._frame_at else SECOND_AFTER)
        try:
            save_frame(self.ffmpeg, segment.path, Path(self.database_path).parent, self.channel)
        except (OSError, subprocess.SubprocessError) as error:
            log.warning("Кадр для пресетов не сохранён: %s", error)

    def _refresh_settings(self, database) -> None:
        before = self.settings
        self.settings = refreshed(before, self._settings_source)
        self.history.mode = self.settings.scoring_mode
        if self.settings.per_streamer != before.per_streamer:
            self._learn(database)

    def _make_clips(self, segments, analyzed, chat, database, final: bool) -> None:
        if not segments or (analyzed < WARMUP_SECONDS and not final):
            return
        segments = [s for s in segments if s.path.exists()]
        if not segments:
            return
        current = self.settings
        if current.per_streamer and time.monotonic() - self._learned_at >= RELEARN_SECONDS:
            self._learn(database)
        events = self._calibrator.apply(
            self.history.events(chat.messages(since=self.history.start))
        )
        if current.scoring_mode == "chat" and chat.total:
            # Порог проверяется по итоговой оценке: клип, который в списке окажется ниже порога,
            # не вырезается вовсе.
            events = [replace(e, base_score=e.score, score=chat_score(e.score, e.features))
                      for e in events]
        ready = []
        for event in events:
            # Одно событие видно на многих проходах: считаем его один раз.
            if not any(a - 3 <= event.peak <= b + 3 for a, b in self._seen) and (
                final or event.end + SETTLE_SECONDS <= analyzed
            ):
                self._seen.append((event.start, event.end))
                self.report.events += 1
            if event.score < current.interest_threshold:
                continue
            if current.require_evidence and not confirmed(event):
                continue
            # Ждём, пока событие закончится и будет записан контекст после него.
            if not final and event.end + current.post_roll_seconds + SETTLE_SECONDS > analyzed:
                continue
            if event.peak >= segments[0].start and not self._covered(event):
                ready.append(event)
        # Лимит достаётся сначала самым сильным событиям.
        saved_before = self.report.saved
        for event in sorted(ready, key=lambda e: -e.score):
            if self.cancel.is_set() and self.report.saved > saved_before:
                break
            if self._covered(event):
                continue
            if not self._budget.take(analyzed):
                self._skipped.append((event.start, event.end))
                continue
            self._save(event, segments, analyzed, database)

    def _make_manual(self, segments, analyzed: float, chat, database, final: bool) -> None:
        segments = [s for s in segments if s.path.exists()]
        if not segments:
            return
        waiting = []
        for moment in self._marked:
            if not final and analyzed < moment + MANUAL_TAIL:
                waiting.append(moment)  # хвост момента ещё не записан
                continue
            end = min(moment + MANUAL_TAIL, analyzed)
            start = max(end - self.settings.clip_max_seconds, segments[0].start)
            if end - start < 1:
                continue
            event = self.history.marked(chat.messages(since=self.history.start), start, end)
            self._render(event, start, end, segments, database, liked=True)
        self._marked = waiting

    def _covered(self, event: Event) -> bool:
        return any(
            start - REPEAT_GAP <= event.peak <= end + REPEAT_GAP
            for start, end in (*self._handled, *self._skipped)
        )

    def _save(self, event: Event, segments, analyzed: float, database) -> None:
        current = self.settings
        start, end = clip_bounds(
            event, np.concatenate((np.zeros(self.history.first), self.history.loudness)),
            analyzed, current.clip_min_seconds, current.clip_max_seconds,
            current.pre_roll_seconds, current.post_roll_seconds,
        )
        # Соседние клипы не должны повторять друг друга.
        earlier = [b for a, b in self._handled if a < start < b]
        if earlier:  # убираем повтор, но не делаем клип короче минимума
            start = max(start, min(max(earlier), event.start, end - current.clip_min_seconds))
        start = max(start, segments[0].start)  # более ранняя запись уже удалена
        self._render(event, start, end, segments, database)

    def _render(self, event: Event, start: float, end: float, segments, database,
                liked: bool | None = None) -> None:
        current = self.settings
        preset, banner, warning = self.look.current()  # могли сменить во время эфира
        if warning and warning not in self.report.message:
            self.report.message = f"{self.report.message} {warning}".strip()
        needed = [
            s for s in segments if s.end > start - TRIM_MARGIN and s.start < end + TRIM_MARGIN
        ]
        if not any(s.end > start and s.start < end for s in needed):
            return
        self._handled.append((start, end))
        joined = needed[0].path.parent / "clip_source.ts"
        try:
            join_segments(self.ffmpeg, needed, joined)
            info = probe(self.ffprobe, joined)
            day = date.today().isoformat()
            target = free_name(
                clip_folder(current.library_root, self.channel, day), f"{self.channel}_{day}"
            )
            offset = max(start - needed[0].start, 0.0)
            length = min(end - start, info.duration - offset)
            with self.render_slots:
                export_clip(self.ffmpeg, self.ffprobe, info, offset, length, target,
                            preset, current.encoder, banner=banner)
            total = length + (banner.info.duration if banner else 0)
            source = self._keep_source(joined, target.stem)
            metrics = {**self.history.metrics(start, end), "mode": current.scoring_mode}
            # Без сообщений чата смех оценить не по чему: оценка остаётся обычной.
            if event.base_score is not None:  # формула чата уже применена до порога
                metrics["classic_score"] = event.base_score
            elif current.scoring_mode == "chat" and self._chat is not None and self._chat.total:
                metrics["classic_score"] = event.score  # ручная метка: порога у неё нет
                event = replace(event, score=chat_score(event.score, event.features))
            clip_id = database.add_clip(NewClip(
                streamer=self.channel, title=target.stem, file_path=str(target),
                stream_date=day, duration=total, size_bytes=target.stat().st_size,
                score=event.score, event_start=event.start, event_end=event.end,
                preset_name=preset.name, features=event.features,
                preset_json=json.dumps(asdict(preset), ensure_ascii=False),
                source_path=source, source_start=offset, source_duration=length,
                source_owned=source is not None,
                metrics=metrics,
                chat=self._chat_around(start, end),
                banner_info=banner.description() if banner else None,
                thumbnail_path=make_thumbnail(
                    self.ffmpeg, target, total, current.library_root
                ),
            ))
            if liked is not None:  # нажатие само по себе означает «интересно»
                database.set_feedback(clip_id, liked)
        except (MediaError, OSError, ValueError, sqlite3.Error,
                subprocess.SubprocessError) as error:
            # Один неудачный клип не должен останавливать анализ эфира.
            log.exception("Клип не создан")
            self.report.message = f"Часть клипов не создана: {error}"
            return
        finally:
            joined.unlink(missing_ok=True)
        self.report.saved += 1
        self.on_clip(SavedClip(Clip(start, end, event), target, clip_id))

    def _chat_around(self, start: float, end: float) -> list:
        """Сообщения вокруг клипа: [секунда от начала клипа, текст]. Ники не сохраняются."""
        if self._chat is None:
            return []
        return [
            [round(m.time - start, 1), MENTION.sub("@…", m.text)[:200]]
            for m in self._chat.messages(since=start - CHAT_BEFORE)
            if m.time <= end + CHAT_AFTER
        ][:CHAT_LIMIT]

    def _keep_source(self, joined: Path, stem: str) -> str | None:
        """Сохраняет исходный фрагмент для редактора. Неудача не отменяет клип."""
        if not self.settings.keep_sources:
            return None
        target = Path(self.settings.library_root) / SOURCES_DIR / f"{stem}_{time.time_ns()}.ts"
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(joined, target)
        except OSError as error:
            log.warning("Исходник клипа не сохранён: %s", error)
            return None
        return str(target)

    def _cleanup(self, segments, analyzed: float) -> None:
        while self._removed < len(segments):
            segment = segments[self._removed]
            if segment.end >= analyzed - KEEP_SECONDS:
                break
            try:
                segment.path.unlink(missing_ok=True)
            except OSError as error:  # занят: удалится вместе с буфером после эфира
                log.warning("Сегмент не удалён: %s", error)
            self._removed += 1
