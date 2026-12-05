"""Локальное видео: автоматический анализ после выбора файла и ручная нарезка."""

import logging
import os
import threading
from pathlib import Path

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView, QComboBox, QDoubleSpinBox, QFileDialog, QFormLayout, QHBoxLayout,
    QHeaderView, QLineEdit, QProgressBar, QPushButton, QSlider, QTableWidget,
    QTableWidgetItem,
)

from streamix.clips.presets import PresetManager
from streamix.core import power
from streamix.clips.exporter import export_clip, free_name
from streamix.core.database import Database
from streamix.core.environment import find_tool, format_size
from streamix.core.settings import SettingsManager
from streamix.detection.events import REASON_LABELS
from streamix.media.probe import MediaError, MediaInfo, probe
from streamix.media.runner import Cancelled
from streamix.pipeline import SavedClip, process_video
from streamix.ui import workers
from streamix.ui.feedback import Rating
from streamix.ui.live_panel import LivePanel
from streamix.ui.pages.common import EmptyHint, Page, card, label

log = logging.getLogger(__name__)

MANUAL_DIR_NAME = "Manual"
TABLE_COLUMNS = ("Клип", "Стример", "Фрагмент", "Оценка", "Сигналы", "Правдива?")
VIDEO_FILTER = "Видео (*.mp4 *.mkv *.mov *.avi *.webm *.ts *.flv);;Все файлы (*)"


def format_time(seconds: float) -> str:
    total = int(seconds)
    return f"{total // 3600}:{total % 3600 // 60:02}:{total % 60:02}"


class _Progress(QObject):
    changed = Signal(int)
    stage = Signal(str)
    clip = Signal(object)


class AnalysisPage(Page):
    live_changed = Signal(bool)  # идёт ли анализ трансляции
    clip_added = Signal()        # в библиотеке появился новый клип
    stop_state = Signal(bool, bool)  # идёт ли работа и принята ли уже остановка

    def __init__(self, settings: SettingsManager, database: Database, presets: PresetManager):
        super().__init__("Анализируй")
        self.database = database
        self.database_path = database.path
        self.settings = settings
        self.presets = presets
        self.info: MediaInfo | None = None
        self.output: Path | None = None
        self._task = None
        self._cancel = threading.Event()
        self._progress = _Progress()

        file_card, file_layout = card()
        options = QFormLayout()
        self.streamer_edit = QLineEdit(settings.current.local_streamer)
        options.addRow("Стример (имя папки)", self.streamer_edit)
        self.preset_box = QComboBox()
        self.preset_box.addItems(presets.names())
        self.preset_box.setCurrentText(settings.current.preset)
        self.preset_box.textActivated.connect(self._remember_preset)
        options.addRow("Пресет 9:16", self.preset_box)
        file_layout.addLayout(options)
        self.open_button = QPushButton("Выбрать видеофайл")
        self.open_button.setObjectName("primary")
        self.open_button.clicked.connect(self.choose_file)
        file_layout.addWidget(self.open_button, 0, Qt.AlignmentFlag.AlignLeft)
        self.file_info = label("Файл не выбран.", "muted")
        file_layout.addWidget(self.file_info)
        self.body.addWidget(file_card)

        self.live = LivePanel(
            settings, self.database_path,
            self._current_look,
            lambda: self._task is not None,
        )
        self.live.starting.connect(self._live_starting)
        self.live.changed.connect(self._update_buttons)
        self.live.finished.connect(self._live_finished)
        self.live.clip.connect(self._add_row)
        self.live.clip.connect(lambda _: self.clip_added.emit())
        self.body.addWidget(self.live)

        auto_card, auto_layout = card()
        auto_layout.addWidget(label("Ход анализа и клипы"))
        auto_layout.addWidget(label(
            "Файл анализируется сразу после выбора. Учитываются смех, крик, "
            "громкость, резкие звуки и движение на экране.",
            "muted",
        ))
        row = QHBoxLayout()
        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        row.addWidget(self.progress_bar, 1)
        self.cancel_button = QPushButton("Остановить")
        self.cancel_button.clicked.connect(self.stop)
        row.addWidget(self.cancel_button)
        auto_layout.addLayout(row)
        self.status = label("", "muted")
        auto_layout.addWidget(self.status)
        self.table = QTableWidget(0, len(TABLE_COLUMNS))
        self.table.setHorizontalHeaderLabels(TABLE_COLUMNS)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(36)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setMinimumHeight(260)
        self.table.cellDoubleClicked.connect(
            lambda row, _: self._open(Path(self.table.item(row, 0).toolTip()))
        )
        EmptyHint(self.table, "Здесь появятся клипы: выберите видеофайл или запустите эфир.")
        auto_layout.addWidget(self.table)
        self.body.addWidget(auto_card)

        cut_card, cut_layout = card()
        cut_layout.addWidget(label("Ручная нарезка"))
        form = QFormLayout()
        self.start_box = self._seconds_box(0.0, 0.0)
        self.length_box = self._seconds_box(1.0, 20.0)
        form.addRow("Начало", self.start_box)
        form.addRow("Длительность", self.length_box)
        cut_layout.addLayout(form)

        row = QHBoxLayout()
        self.export_button = QPushButton("Создать клип")
        self.export_button.setObjectName("primary")
        self.export_button.clicked.connect(self.export)
        self.play_button = QPushButton("Открыть клип")
        self.play_button.clicked.connect(lambda: self._open(self.output))
        self.folder_button = QPushButton("Открыть папку")
        self.folder_button.clicked.connect(lambda: self._open(self.output.parent))
        for button in (self.export_button, self.play_button, self.folder_button):
            row.addWidget(button)
        row.addStretch()
        cut_layout.addLayout(row)
        self.body.addWidget(cut_card)
        self.body.addStretch()

        self._progress.changed.connect(self.progress_bar.setValue)
        self._progress.stage.connect(
            lambda text: None if self._cancel.is_set() else self.status.setText(text)
        )
        self._progress.clip.connect(self._add_row)
        self._progress.clip.connect(lambda _: self.clip_added.emit())
        self._update_buttons()

    def _current_look(self, streamer: str = ""):
        """Пресет и настройки на данный момент; вызывается и из потоков анализа."""
        current = self.settings.current
        return self.presets.pick(current, streamer), current

    def _seconds_box(self, minimum: float, value: float) -> QDoubleSpinBox:
        box = QDoubleSpinBox()
        box.setRange(minimum, 24 * 3600)
        box.setDecimals(1)
        box.setSuffix(" с")
        box.setValue(value)
        return box

    @property
    def busy(self) -> bool:
        return self._task is not None or self.live.active

    def _update_buttons(self) -> None:
        power.keep_awake(self.busy)
        self.open_button.setEnabled(not self.busy)
        self.live_changed.emit(self.live.active)
        self.live.set_blocked(self._task is not None)
        self.streamer_edit.setEnabled(not self.busy)  # пресет можно менять и во время анализа
        self.export_button.setEnabled(not self.busy and self.info is not None)
        stopping = self.live.stopping if self.live.active else self._cancel.is_set()
        self.cancel_button.setEnabled(self.busy and not stopping)
        if not self.busy:
            self.cancel_button.setText("Остановить")
        done = self.output is not None
        self.play_button.setEnabled(done)
        self.folder_button.setEnabled(done)
        self.stop_state.emit(self.busy, self.busy and stopping)

    def _remember_preset(self, name: str) -> None:
        try:
            self.settings.update(preset=name)
        except OSError:
            log.exception("Не удалось запомнить пресет")

    def refresh(self) -> None:
        """Отметки, названия и пресеты могли измениться на других страницах."""
        self._sync_rows()
        self.preset_box.clear()
        self.preset_box.addItems(self.presets.names())
        self.preset_box.setCurrentText(self.settings.current.preset)

    def _sync_rows(self) -> None:
        for row in range(self.table.rowCount()):
            rating = self.table.cellWidget(row, len(TABLE_COLUMNS) - 1)
            if rating is None:
                continue
            rating.reload()
            clip = self.database.get_clip(rating.clip_id)
            if clip:
                item = self.table.item(row, 0)
                item.setText(Path(clip["file_path"]).name)
                item.setToolTip(clip["file_path"])

    def stop(self) -> None:
        """Остановка занимает несколько секунд, поэтому нажатие сразу отражается на кнопке."""
        if self.live.active:
            self.live.stop_all()
        else:
            self._cancel.set()
        self.cancel_button.setEnabled(False)
        self.cancel_button.setText("Останавливаю…")
        self.status.setText("Останавливаю: дописываю начатый клип…")
        self.stop_state.emit(True, True)

    def choose_file(self) -> None:
        if self.busy:
            return
        path, _ = QFileDialog.getOpenFileName(self, "Выберите видео", "", VIDEO_FILTER)
        if path:
            self.load_file(Path(path))

    def load_file(self, path: Path) -> None:
        if self.busy:
            return
        ffprobe = find_tool("ffprobe", self.settings.current.ffmpeg_dir)
        if not ffprobe:
            self.file_info.setText("FFprobe не найден. Укажите папку FFmpeg в настройках.")
            return
        self._cancel.clear()
        self.info = None
        self.output = None
        self.status.setText("")
        self.progress_bar.setValue(0)
        self.table.setRowCount(0)
        self.file_info.setText("Читаю файл…")
        self._start(workers.Task(probe, ffprobe, path), self._loaded, self._load_failed)

    def _loaded(self, info: MediaInfo) -> None:
        self._task = None
        self.info = info
        audio = info.audio_codec or "нет звука"
        self.file_info.setText(
            f"{info.path.name}\n{format_time(info.duration)} · {info.width}×{info.height} · "
            f"{info.fps:.0f} к/с · {info.video_codec} / {audio} · "
            f"{format_size(info.path.stat().st_size)}"
        )
        self.start_box.setMaximum(max(info.duration - 0.5, 0))
        self.start_box.setValue(0)
        self.length_box.setValue(
            min(float(self.settings.current.clip_max_seconds), info.duration)
        )
        self._update_buttons()
        self.analyze()

    def analyze(self) -> None:
        if self.busy or self.info is None:
            return
        current = self.settings.current
        ffmpeg = find_tool("ffmpeg", current.ffmpeg_dir)
        ffprobe = find_tool("ffprobe", current.ffmpeg_dir)
        if not ffmpeg or not ffprobe:
            self.status.setText("FFmpeg не найден. Укажите его папку в настройках.")
            return
        if not current.library_root:
            self.status.setText(
                "Выберите папку сохранения в настройках и откройте файл ещё раз."
            )
            return
        try:
            current = self.settings.update(
                local_streamer=self.streamer_edit.text().strip() or "Local",
            )
        except OSError:
            log.exception("Не удалось сохранить настройки анализа")
        info = self.info
        streamer = self.streamer_edit.text()
        preset = self.presets.pick(current, streamer)
        self._cancel.clear()
        self.table.setRowCount(0)
        self.progress_bar.setValue(0)

        def progress(stage: str, part: float) -> None:
            self._progress.stage.emit(stage + "…")
            self._progress.changed.emit(int(part * 100))

        job = lambda: process_video(
            ffmpeg, ffprobe, info, current, streamer, preset, self.database_path,
            self._cancel, progress, self._progress.clip.emit,
            lambda: self._current_look(streamer),
        )
        self._start(workers.Task(job), self._analyzed, self._export_failed)

    def _live_starting(self) -> None:
        self._cancel.clear()
        self.table.setRowCount(0)
        # Длительность эфира неизвестна: полоса показывает только, что идёт работа.
        self.progress_bar.setRange(0, 100 if self.settings.current.performance_mode else 0)
        self.status.setText("")

    def _live_finished(self, summary: str) -> None:
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.status.setText(summary)
        self._update_buttons()

    def _add_row(self, saved: SavedClip) -> None:
        row = self.table.rowCount()
        self.table.insertRow(row)
        event = saved.clip.event
        values = (
            saved.path.name,
            saved.path.parent.parent.name,  # Lists/<стример>/<дата>/клип
            f"{format_time(saved.clip.start)} — {format_time(saved.clip.end)}",
            str(event.score),
            ", ".join(REASON_LABELS[name] for name in event.reasons),
        )
        for column, value in enumerate(values):
            item = QTableWidgetItem(value)
            item.setToolTip(str(saved.path) if column == 0 else value)
            self.table.setItem(row, column, item)
        self.table.setCellWidget(row, len(values), Rating(self.database, saved.clip_id))

    def _analyzed(self, report) -> None:
        self._task = None
        if report.cancelled:
            text = f"Остановлено. Сохранено клипов: {report.saved}."
        elif report.saved:
            self.progress_bar.setValue(100)
            text = (f"Готово. Событий: {report.events}, клипов: {report.saved}. "
                    "Двойной щелчок по строке открывает клип.")
        elif report.unconfirmed:
            self.progress_bar.setValue(100)
            text = (f"Клипов нет: громких моментов без смеха и крика — {report.unconfirmed}, "
                    "они пропущены (настраивается в Налаштунки → Отбор клипов).")
        else:
            self.progress_bar.setValue(100)
            text = (f"Моментов выше порога {self.settings.current.interest_threshold} не найдено "
                    f"(лучшая оценка {report.best_score}).")
        self.status.setText(f"{text} {report.warning}".strip())
        self._update_buttons()

    def _load_failed(self, message: str) -> None:
        self._task = None
        self.file_info.setText(message)
        self._update_buttons()

    def export(self) -> None:
        if self.busy or self.info is None:
            return
        current = self.settings.current
        ffmpeg = find_tool("ffmpeg", current.ffmpeg_dir)
        ffprobe = find_tool("ffprobe", current.ffmpeg_dir)
        if not ffmpeg or not ffprobe:
            self.status.setText("FFmpeg не найден. Укажите его папку в настройках.")
            return
        if not current.library_root:
            self.status.setText("Сначала выберите папку сохранения в настройках.")
            return
        target = free_name(Path(current.library_root) / MANUAL_DIR_NAME, self.info.path.stem[:60])
        preset = self.presets.pick(current, self.streamer_edit.text())
        arguments = (
            ffmpeg, ffprobe, self.info, self.start_box.value(), self.length_box.value(),
            target, preset, current.encoder,
        )
        self._cancel.clear()
        self.output = None
        self.progress_bar.setValue(0)
        self.status.setText("Кодирую…")

        def job():
            try:
                encoder = export_clip(
                    *arguments, cancel=self._cancel,
                    on_progress=lambda part: self._progress.changed.emit(int(part * 100)),
                )
            except Cancelled:
                return None
            return target, encoder

        self._start(workers.Task(job), self._exported, self._export_failed)

    def _exported(self, result) -> None:
        self._task = None
        if result is None:
            self.progress_bar.setValue(0)
            self.status.setText("Остановлено.")
        else:
            self.output, encoder = result
            name = "NVENC" if encoder == "nvenc" else "процессор"
            self.progress_bar.setValue(100)
            self.status.setText(
                f"Готово ({name}, {format_size(self.output.stat().st_size)}). "
                f"Клип сохранён в папку {MANUAL_DIR_NAME}."
            )
            self.status.setToolTip(str(self.output))
        self._update_buttons()

    def _export_failed(self, message: str) -> None:
        self._task = None
        self.progress_bar.setValue(0)
        self.status.setText(message)
        self._update_buttons()

    def _start(self, task: workers.Task, done, failed) -> None:
        self._task = task
        task.signals.done.connect(done)
        task.signals.failed.connect(failed)
        self._update_buttons()
        workers.start(task)

    def _open(self, path: Path) -> None:
        try:
            os.startfile(path)
        except OSError as error:
            log.warning("Не удалось открыть %s: %s", path, error)
            self.status.setText(f"Не удалось открыть: {error}")

    def shutdown(self) -> None:
        """Прерывает кодирование перед закрытием окна."""
        self.live.shutdown()
        self._cancel.set()
