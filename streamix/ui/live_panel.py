"""Прямые трансляции: до десяти эфиров одновременно, каждый в своей сессии.

Сессии не зависят друг от друга: ошибка или остановка одной не трогает остальные. Общая у них
только очередь нарезки (RENDER_SLOTS клипов одновременно).
"""

import logging
import threading
import time
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

from PySide6.QtCore import QObject, QThreadPool, Signal
from PySide6.QtWidgets import QApplication, QComboBox, QFrame, QHBoxLayout, QPushButton, QVBoxLayout

from streamix.core.environment import find_tool, format_size, free_space_bytes
from streamix.core.settings import SettingsManager
from streamix.core.twitch_url import MAX_STREAMS, parse_channels
from streamix.live import RENDER_SLOTS, LiveReport, LiveSession, LiveStatus
from streamix.sources.chat import ChatReader
from streamix.sources.twitch import TwitchUnavailable, open_stream
from streamix.ui import hotkey, workers
from streamix.ui.live_cards import StreamState
from streamix.ui.pages.common import label
from streamix.ui.streams import StreamList, StreamRow

log = logging.getLogger(__name__)

WAIT_SECONDS = 60      # как часто проверяется канал, у которого ждём эфир
RECONNECTS = 3         # без ожидания: столько попыток вернуться в прервавшийся эфир
RECONNECT_SECONDS = 20
STABLE_SECONDS = 120   # после такой работы попытки считаются заново
NOTE_FROM = 4          # с этого числа эфиров показываем, чего они требуют
MBIT_PER_STREAM = 8    # эфир 1080p60 берёт примерно 6–8 Мбит/с
GB_PER_STREAM_HOUR = 1.3  # клипы и исходники при полном лимите клипов, с округлением вверх
IDLE_NOTE = "Первые клипы появятся не раньше чем через минуту после запуска."


def format_time(seconds: float) -> str:
    total = int(seconds)
    return f"{total // 3600}:{total % 3600 // 60:02}:{total % 60:02}"


def load_note(count: int, free: int | None) -> str:
    if count < NOTE_FROM:
        return ""
    text = (f"Эфиров: {count}. Нужно примерно {count * MBIT_PER_STREAM} Мбит/с интернета "
            f"и до {count * GB_PER_STREAM_HOUR:.0f} ГБ диска в час")
    if free is not None:
        text += f" (свободно {format_size(free)})"
    return text + ". Игры и монтаж в это время могут подтормаживать."


class _Run(QObject):
    """Один эфир. Живёт в UI-потоке, поэтому сигналы рабочего потока приходят сюда."""

    status = Signal(object)
    clip = Signal(object)
    waiting_started = Signal()
    reconnecting = Signal(int)  # номер попытки

    def __init__(self, panel: "LivePanel", row: StreamRow, channel: str):
        super().__init__(panel)
        self.panel, self.row, self.channel = panel, row, channel
        self.cancel = threading.Event()
        self.session: LiveSession | None = None
        self.task: workers.Task | None = None
        self.active = True
        self.broken = False  # эфир не удалось анализировать
        self.last: LiveStatus | None = None
        self.message = ""  # итог или причина ошибки, для карточки на «Доске»
        self.saved = 0
        self.before = 0       # клипы прошлых эфиров этого запуска
        self.waiting = False  # эфира нет, ждём
        self.waiting_started.connect(self.show_waiting)
        self.reconnecting.connect(self.show_reconnecting)
        self.status.connect(self.show_status)
        self.clip.connect(self.add_clip)

    def show_status(self, status: LiveStatus) -> None:
        if not self.active or self.cancel.is_set():
            return
        self.last = status
        self.waiting = False
        self.panel.show_streams()
        self.row.set_status(
            f"{self.channel}: в эфире · записано {format_time(status.recorded)}, "
            f"разобрано {format_time(status.analyzed)} · событий: {status.events}, "
            f"клипов: {self.before + status.clips}\nЗвук: {status.audio} · Изображение: {status.video} · "
            f"Чат: {status.chat}"
        )

    def show_waiting(self) -> None:
        self._show_pause(f"{self.channel}: жду эфира, проверяю раз в {WAIT_SECONDS} с.")

    def show_reconnecting(self, attempt: int) -> None:
        self._show_pause(
            f"{self.channel}: связь с эфиром прервалась или он кончился, "
            f"переподключаюсь ({attempt} из {RECONNECTS})."
        )

    def _show_pause(self, text: str) -> None:
        if not self.active or self.cancel.is_set():
            return
        self.waiting, self.last, self.session = True, None, None
        self.before = self.saved
        self.row.set_status(text + (f" Сохранено клипов: {self.saved}." if self.saved else ""))
        self.panel.show_streams()

    def add_clip(self, saved) -> None:
        self.saved += 1
        self.panel.clip.emit(saved)
        self.panel.show_streams()

    def state(self) -> StreamState:
        if not self.active:
            name = "failed" if self.broken else "done"
        elif self.cancel.is_set():
            name = "stopping"
        else:
            name = "live" if self.last else "waiting" if self.waiting else "connecting"
        recorded, analyzed = (self.last.recorded, self.last.analyzed) if self.last else (0.0, 0.0)
        return StreamState(self.channel, name, recorded, analyzed, self.saved, self.message)

    def stop(self) -> None:
        if not self.active or self.cancel.is_set():
            return
        self.cancel.set()
        self.row.stop_button.setEnabled(False)
        self.row.stop_button.setText("Останавливаю…")
        what = " ожидание…" if self.waiting else ", дописываю начатый клип…"
        self.row.set_status(f"{self.channel}: останавливаю{what}")
        self.panel.changed.emit()
        self.panel.show_streams()

    def done(self, report: LiveReport) -> None:
        head = "остановлено" if report.stopped_by_user else "анализ завершён"
        self.saved = report.saved
        self.message = report.message
        self._finish(f"{self.channel}: {head}. Сохранено клипов: {report.saved}. {report.message}")

    def failed(self, message: str) -> None:
        self.broken = True
        self.message = message
        self._finish(f"{self.channel}: {message}")

    def _finish(self, text: str) -> None:
        self.active = False
        self.session = None
        self.row.stop_button.hide()
        self.row.set_status(text.strip())
        self.panel.run_finished(self)


class LivePanel(QFrame):
    starting = Signal()      # перед запуском новой группы эфиров
    changed = Signal()       # эфиры запущены, останавливаются или закончились
    finished = Signal(str)   # закончились все; текст — общий итог
    clip = Signal(object)
    streams_changed = Signal(list)  # StreamState каждого эфира

    def __init__(
        self, settings: SettingsManager, database_path: Path, look: Callable,
        other_busy: Callable[[], bool],
    ):
        super().__init__()
        self.setObjectName("card")
        self.settings, self.database_path = settings, database_path
        self._look, self._other_busy = look, other_busy  # look(стример) → (пресет, настройки)
        self.runs: list[_Run] = []
        # Свой пул: долгие эфиры не должны занимать потоки предпросмотра и миниатюр.
        self._pool = QThreadPool(self)
        self._pool.setMaxThreadCount(MAX_STREAMS)
        self._slots = threading.BoundedSemaphore(RENDER_SLOTS)
        self._hotkey = hotkey.GlobalHotkey(self.cut_now)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(8)
        layout.addWidget(label("Прямые трансляции Twitch"))
        self.streams = StreamList()
        self.streams.changed.connect(self._show_load)
        self.streams.submitted.connect(self.start)
        self.streams.stop_requested.connect(self.stop_row)
        layout.addWidget(self.streams)
        self.load_label = label("", "muted")
        self.load_label.hide()
        layout.addWidget(self.load_label)
        row = QHBoxLayout()
        self.start_button = QPushButton("Запустить анализ")
        self.start_button.setObjectName("primary")
        self.start_button.clicked.connect(self.start)
        row.addWidget(self.start_button)
        row.addStretch()
        layout.addLayout(row)
        self.info = label(IDLE_NOTE, "muted")
        layout.addWidget(self.info)
        cut_row = QHBoxLayout()
        self.cut_target = QComboBox()
        self.cut_target.setMinimumWidth(180)
        self.cut_target.hide()
        cut_row.addWidget(self.cut_target)
        self.cut_button = QPushButton("Вырезать сейчас")
        self.cut_button.setEnabled(False)
        self.cut_button.clicked.connect(self.cut_now)
        cut_row.addWidget(self.cut_button)
        self.cut_info = label("Во время эфира сохраняет последние секунды как клип.", "muted")
        cut_row.addWidget(self.cut_info, 1)
        layout.addLayout(cut_row)

    @property
    def render_slots(self) -> threading.BoundedSemaphore:
        """Очередь кодирования: эфиры и редактор не кодируют всё разом."""
        return self._slots

    @property
    def active(self) -> bool:
        return any(run.active for run in self.runs)

    @property
    def stopping(self) -> bool:
        """Все ещё идущие эфиры уже получили команду остановиться."""
        return self.active and all(run.cancel.is_set() for run in self.runs if run.active)

    def set_blocked(self, other_busy: bool) -> None:
        """other_busy — идёт анализ файла или кодирование: эфиры запускать нельзя."""
        active = self.active
        self.streams.set_locked(active or other_busy)
        self.start_button.setEnabled(not active and not other_busy)
        self.start_button.setText("Идёт анализ…" if active else "Запустить анализ")
        self.cut_button.setEnabled(active)
        if not active:
            self._hotkey.unregister()

    def start(self) -> None:
        if self.active or self._other_busy():
            self.info.setText("Сначала остановите текущий анализ.")
            return
        channels, problem = parse_channels(self.streams.urls())
        if problem:
            self.info.setText(problem)
            return
        current = self.settings.current
        ffmpeg = find_tool("ffmpeg", current.ffmpeg_dir)
        ffprobe = find_tool("ffprobe", current.ffmpeg_dir)
        if not ffmpeg or not ffprobe:
            self.info.setText("FFmpeg не найден. Укажите его папку в настройках.")
            return
        if not current.library_root:
            self.info.setText("Сначала выберите папку сохранения в настройках.")
            return
        wait = self.streams.wait_box.isChecked()
        self.starting.emit()
        self.info.setText(IDLE_NOTE)
        for row in self.streams.rows:
            row.set_status("")
        for run in self.runs:
            run.deleteLater()
        self.runs = [_Run(self, self.streams.rows[number], channel) for number, channel in channels]
        self.cut_target.clear()
        for run in self.runs:
            run.row.set_status(f"{run.channel}: проверяю трансляцию…")
            run.row.stop_button.setText("Стоп")
            run.row.stop_button.setEnabled(True)
            run.row.stop_button.show()
            self.cut_target.addItem(run.channel)
            self._launch(run, ffmpeg, ffprobe, current, wait)
        self.cut_target.setVisible(len(self.runs) > 1)
        self.changed.emit()
        self.show_streams()
        if self._hotkey.register(int(self.window().winId())):
            where = " Относится к выбранному эфиру." if len(self.runs) > 1 else ""
            self.cut_info.setText(f"Горячая клавиша: {hotkey.TITLE} (работает и в браузере).{where}")
        else:
            self.cut_info.setText(f"{hotkey.TITLE} занята другой программой, нажимайте кнопку.")

    def _launch(self, run: _Run, ffmpeg: str, ffprobe: str, current, wait: bool) -> None:
        database_path, slots = self.database_path, self._slots
        look = lambda: self._look(run.channel)  # у каждого эфира может быть свой пресет
        first = look()[0]

        def analyze(preset) -> LiveReport:
            stream = open_stream(run.channel)
            if run.cancel.is_set():  # остановили, пока шло подключение
                stream.close()
                return LiveReport(stopped_by_user=True)
            session = LiveSession(
                ffmpeg, ffprobe, run.channel, current, preset, database_path, run.cancel,
                run.status.emit, run.clip.emit, slots, look,
            )
            run.session = session
            return session.run(stream, ChatReader(run.channel))

        def job():
            saved, preset = 0, first
            ended, attempt = None, 0  # отчёт прервавшегося эфира и попытки вернуться
            while True:
                started = time.monotonic()
                try:
                    report = analyze(preset)
                except TwitchUnavailable:
                    if not wait and ended is None:
                        raise  # эфира не было с самого начала
                else:
                    saved += report.saved
                    if report.stopped_by_user or run.cancel.is_set():
                        return replace(report, saved=saved)
                    if ended is None or time.monotonic() - started >= STABLE_SECONDS:
                        attempt = 0
                    ended = report
                run.session = None
                if wait:
                    run.waiting_started.emit()
                elif attempt < RECONNECTS:
                    attempt += 1
                    run.reconnecting.emit(attempt)
                else:
                    return replace(ended, saved=saved)
                if run.cancel.wait(WAIT_SECONDS if wait else RECONNECT_SECONDS):
                    return LiveReport(saved=saved, stopped_by_user=True)
                preset = look()[0]  # за время паузы пресет могли поменять

        run.task = workers.Task(job)
        run.task.signals.done.connect(run.done)
        run.task.signals.failed.connect(run.failed)
        self._pool.start(run.task)

    def stop_row(self, row: StreamRow) -> None:
        for run in self.runs:
            if run.row is row:
                run.stop()

    def show_streams(self) -> None:
        self.streams_changed.emit([run.state() for run in self.runs])

    def stop_channel(self, channel: str) -> None:
        for run in self.runs:
            if run.channel == channel:
                run.stop()

    def stop_all(self) -> None:
        for run in self.runs:
            run.stop()

    def run_finished(self, run: _Run) -> None:
        self.show_streams()
        index = self.cut_target.findText(run.channel)
        if index >= 0:
            self.cut_target.removeItem(index)
        active = self.active
        self.set_blocked(self._other_busy())
        self.changed.emit()
        if active:
            return
        self.cut_target.hide()
        saved = sum(r.saved for r in self.runs)
        worked = [r for r in self.runs if not r.broken]
        if not worked:
            self.finished.emit("Анализ не удался. Причина написана под ссылкой.")
            return
        head = "Остановлено." if all(r.cancel.is_set() for r in worked) else "Анализ завершён."
        self.finished.emit(f"{head} Сохранено клипов: {saved}.")

    def cut_now(self) -> None:
        channel = self.cut_target.currentText()
        run = next((r for r in self.runs if r.active and r.channel == channel), None)
        if run is None or run.session is None:
            self.cut_info.setText(
                "Эфир ещё не начался, вырезать пока нечего." if run is not None and run.waiting
                else "Трансляция ещё подключается, нажмите чуть позже."
            )
            return
        run.session.request_manual()
        # Пользователь может смотреть в браузер: подтверждаем звуком.
        QApplication.beep()
        self.cut_info.setText(
            f"{channel}: отмечено. Клип появится в списке через несколько секунд. "
            f"Клавиша: {hotkey.TITLE}."
        )

    def _show_load(self) -> None:
        count = sum(bool(url.strip()) for url in self.streams.urls())
        free = free_space_bytes(self.settings.current.library_root)
        text = load_note(count, free)
        self.load_label.setText(text)
        self.load_label.setVisible(bool(text))

    def shutdown(self) -> None:
        self._hotkey.unregister()
        for run in self.runs:
            run.cancel.set()

    def wait(self) -> None:
        self._pool.waitForDone(60000)
