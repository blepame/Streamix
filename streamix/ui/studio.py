"""Новый редактор клипа: отдельное окно с предпросмотром 9:16 и таймлайном.

Монтаж не меняет исходник: программа хранит, какие куски идут в клип, и кодирует только при
сохранении. Действия записываются в проект, к нему можно вернуться позже.
"""

import json
import logging
import os
import threading
import time
from contextlib import nullcontext
from dataclasses import asdict
from pathlib import Path

import numpy as np
from PySide6.QtCore import QByteArray, QPointF, Qt, QTimer, Signal
from PySide6.QtGui import QImage, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QCheckBox, QDoubleSpinBox, QHBoxLayout, QPushButton, QScrollArea, QVBoxLayout, QWidget,
)

from streamix.analysis import silence
from streamix.analysis.sounds import SoundModelError
from streamix.clips import preview, timeline
from streamix.clips.banner import banner_from_settings, keying_from_settings
from streamix.clips.exporter import export_clip, make_thumbnail
from streamix.clips.presets import Preset, PresetManager
from streamix.core.database import Database
from streamix.core.environment import find_tool
from streamix.core.settings import SettingsManager
from streamix.media.probe import probe
from streamix.media.runner import Cancelled
from streamix.media.stream import stream_ffmpeg
from streamix.media.ts import seek_args
from streamix.ui import studio_drag, workers
from streamix.ui.compose import WIDTH, Placement
from streamix.ui.editor import preset_from_json
from streamix.ui.frame_controls import FrameControls
from streamix.ui.pages.common import label
from streamix.ui.preview import Preview, Screen, show_playing
from streamix.ui.tiktok_panel import run_in_background
from streamix.ui.timeline_widget import PEAK_STEP, TimelineWidget

log = logging.getLogger(__name__)

MARGIN_SECONDS = 60.0  # на столько клип можно растянуть за прежние края
PLAY_WIDTH = 640       # предпросмотр меньше готового клипа: меньше нагрузка во время эфира
SCREEN = (270, 480)   # наименьший предпросмотр; дальше растёт вместе с окном
SIDE_WIDTH = 520      # настройки кадра шире не нужны, всё остальное — предпросмотру


def read_media(ffmpeg: str, info, low: float, high: float, cancel: threading.Event):
    """(кадры для таймлайна, громкость по отрезкам). Берутся только опорные кадры: это дёшево."""
    span = high - low
    before, after = seek_args(info.path, low)
    width, height = 96, 54
    command = [ffmpeg, "-skip_frame", "nokey", *before, "-i", str(info.path), *after,
               "-t", f"{span:.3f}", "-map", "0:v:0", "-an",
               "-vf", f"fps={min(80 / max(span, 1), 1):.5f},scale={width}:{height}",
               "-pix_fmt", "rgb24", "-f", "rawvideo", "pipe:1"]
    step = max(span / 80, 1.0)
    thumbs = []
    for number, chunk in enumerate(stream_ffmpeg(command, width * height * 3, cancel)):
        if len(chunk) == width * height * 3:
            image = QImage(chunk, width, height, width * 3, QImage.Format.Format_RGB888).copy()
            thumbs.append((low + number * step, image))
    peaks = None
    if info.has_audio:
        rate = 4000
        command = [ffmpeg, *before, "-i", str(info.path), *after, "-t", f"{span:.3f}",
                   "-map", "0:a:0", "-vn", "-ac", "1", "-ar", str(rate), "-f", "s16le", "pipe:1"]
        size = int(rate * PEAK_STEP)
        data = b"".join(stream_ffmpeg(command, rate * 2, cancel))
        samples = np.abs(np.frombuffer(data[:len(data) // 2 * 2], dtype=np.int16).astype(np.float32))
        count = len(samples) // size
        if count:
            peaks = samples[:count * size].reshape(count, size).max(axis=1)
            peaks = np.sqrt(peaks / max(float(peaks.max()), 1.0))  # тихое тоже видно
    return thumbs, peaks


class DragScreen(Screen):
    """Кадр 9:16, слои на котором двигаются мышью и масштабируются колесом."""

    dragged = Signal(str, float, float)  # слой, смещение в координатах кадра compose
    zoomed = Signal(str, float)

    def __init__(self):
        super().__init__()
        self.set_flexible(9 / 16, *SCREEN)
        self.setMinimumSize(*SCREEN)
        self.preset = Preset()
        self._part = ""
        self._last = QPointF()
        self.setMouseTracking(True)

    def _frame(self, point: QPointF) -> QPointF:
        target = self.target()
        return (point - QPointF(target.topLeft())) * (WIDTH / max(target.width(), 1))

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._last = self._frame(event.position())
            self._part = studio_drag.hit(self.preset, self._last.x(), self._last.y())

    def mouseMoveEvent(self, event):
        point = self._frame(event.position())
        if not self._part:
            part = studio_drag.hit(self.preset, point.x(), point.y())
            self.setCursor(Qt.CursorShape.SizeVerCursor if part in ("divider", "title")
                           else Qt.CursorShape.OpenHandCursor)
            return
        moved, self._last = point - self._last, point
        self.dragged.emit(self._part, moved.x(), moved.y())

    def mouseReleaseEvent(self, _event):
        self._part = ""

    def wheelEvent(self, event):
        point = self._frame(event.position())
        part = studio_drag.hit(self.preset, point.x(), point.y())
        self.zoomed.emit("video" if part == "divider" else part, event.angleDelta().y() / 120)
        event.accept()


class EditorPreview(Preview):
    """Предпросмотр по кускам монтажа; вместо ползунка времени — таймлайн."""

    moved = Signal(float)         # где идёт воспроизведение (время на ленте клипа)
    playing_changed = Signal(bool)

    def __init__(self, settings: SettingsManager):
        self.segments: timeline.Segments = ()
        self.playhead = 0.0
        self.peek = None  # кадр исходника, который показывают вместо указателя (подрезка)
        self._played_from = 0.0
        super().__init__(settings)
        self.choose_button.hide()
        self.play_button.hide()  # кнопка «Играть» стоит в панели таймлайна
        self.time.hide()
        screen = DragScreen()
        self.layout().replaceWidget(self.screen, screen)
        self.screen.hide()
        self.screen.deleteLater()
        self.screen = screen
        self.layout().setStretchFactor(screen, 1)
        # Во всю ширину окна ползунок громкости не нужен: короткий, рядом с подписью.
        self.volume_label.setWordWrap(False)
        self.volume.setFixedWidth(220)
        self.sound_row.addStretch()
        self.message.setMinimumWidth(0)
        self.message.setMaximumWidth(16777215)
        self.player.finished.connect(self._ended)

    @property
    def position(self) -> float:
        if not self.info or not self.segments:
            return 0.0
        moment = self.peek
        if moment is None:
            moment = timeline.source_time(self.segments, self.playhead)[1]
        return min(moment, max(self.info.duration - 0.1, 0))

    def set_preset(self, preset: Preset) -> None:
        if isinstance(self.screen, DragScreen):
            self.screen.preset = preset
        super().set_preset(preset)

    def seek(self, moment: float) -> None:
        self.peek = None
        playing = self.playing
        self.playhead = moment
        if playing:
            self.play()
        else:
            self.request_frame()

    def show_source(self, moment: float) -> None:
        self.stop()
        self.peek = moment
        self.request_frame()

    def play(self) -> None:
        ffmpeg = find_tool("ffmpeg", self.settings.current.ffmpeg_dir)
        if not ffmpeg or not self.info or not self.segments:
            return
        total = timeline.length(self.segments)
        start = self.playhead if self.playhead < total - 0.2 else 0.0
        pieces, passed = [], 0.0
        for begin, end in self.segments:
            size = end - begin
            if passed + size > start + 0.05:
                skip = max(start - passed, 0.0)
                pieces.append((begin + skip, size - skip))
            passed += size
        # Баннер стоит на своём месте всего клипа, а не того остатка, что играет.
        rest = total - start
        moment = (total * self.moment - start) / max(rest, 0.1)
        self.peek = None
        self._playing_frame, self._playing_banner = None, None
        self._played_from, self._shown = start, 0
        self.player.loop = False
        self.player.width = PLAY_WIDTH
        self.player.pieces = pieces
        self.player.start(ffmpeg, self.info, pieces[0][0],
                          self.banner if 0 < moment < 1 else None, moment)
        show_playing(self.play_button, True)
        self.playing_changed.emit(True)

    def stop(self) -> None:
        was_playing = self.playing
        super().stop()
        if was_playing:
            self.playing_changed.emit(False)

    def _move_slider(self) -> None:
        self.playhead = min(self._played_from + self._shown / preview.FPS,
                            timeline.length(self.segments))
        self._shown += 1
        self.moved.emit(self.playhead)

    def _ended(self, run) -> None:
        if run is self.player.cancel:
            self.stop()


class StudioEditor(QWidget):
    saved = Signal()
    closed = Signal(int)

    def __init__(self, settings: SettingsManager, database: Database, presets: PresetManager,
                 clip_id: int, render_slots=None):
        super().__init__()
        self.settings, self.database, self.clip_id = settings, database, clip_id
        self.render_slots = render_slots or nullcontext()
        self.clip = database.get_clip(clip_id)
        self.result_path: Path | None = None
        self._task = None
        self._silence_task = None
        self._voice = None  # где слышен голос; считается один раз
        self._media_task = None
        self._cancel = threading.Event()
        self._closing = threading.Event()
        self.setWindowTitle(f"Редактор: {self.clip['title']}")
        self.resize(1100, 860)
        saved = settings.current.editor_geometry.encode("ascii", "ignore")
        self._placed = bool(saved) and self.restoreGeometry(QByteArray.fromBase64(saved))

        start = self.clip["source_start"]
        end = start + self.clip["source_duration"]
        self.project_file = timeline.project_path(database.path.parent, clip_id)
        project = timeline.load_project(self.project_file, self.clip["source_path"], self._base())
        preset = preset_from_json(self.clip["preset_json"],
                                  presets.get(self.clip["preset_name"] or ""))
        state = (((round(start, 3), round(end, 3)),), ())
        banner = bool(json.loads(self.clip["banner_info"] or "null"))
        pause = 1.5
        if project:
            try:
                segments = timeline.clean(project["segments"], 0.0, 10 ** 7)
                removed = timeline.clean(project["removed"], 0.0, 10 ** 7)
                if segments:
                    state = (segments, removed)
                preset = preset_from_json(json.dumps(project["preset"]), preset)
                banner, pause = bool(project["banner"]), float(project["pause"])
            except (KeyError, TypeError, ValueError) as error:
                log.warning("Проект монтажа повреждён: %s", error)
        self.history = timeline.History(state)
        self.low = max(min(start - MARGIN_SECONDS, state[0][0][0]), 0.0)
        self.high = max(end, state[0][-1][1])

        layout = QVBoxLayout(self)
        top = QHBoxLayout()
        self.controls = FrameControls()
        self.controls.set_preset(preset)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(self.controls)
        side = QVBoxLayout()
        side.addWidget(scroll, 1)
        self.banner_box = QCheckBox("С баннером (настраивается в Пресеты → Баннер)")
        self.banner_box.setChecked(banner and bool(settings.current.banner_path))
        self.banner_box.setEnabled(bool(settings.current.banner_path))
        side.addWidget(self.banner_box)
        side.addWidget(label(
            "Слои можно двигать мышью прямо на кадре, колесо мыши меняет масштаб. "
            "Границу между камерой и игрой тоже можно тянуть.", "muted"))
        panel = QWidget()
        panel.setLayout(side)
        side.setContentsMargins(0, 0, 0, 0)
        panel.setMaximumWidth(SIDE_WIDTH)
        top.addWidget(panel, 1)
        self.preview = EditorPreview(settings)
        top.addWidget(self.preview, 1)
        layout.addLayout(top, 1)

        tools = QHBoxLayout()
        self.play_button = QPushButton()
        show_playing(self.play_button, False)
        self.play_button.setToolTip("Пробел")
        self.play_button.clicked.connect(self.preview.toggle)
        tools.addWidget(self.play_button)
        self.split_button = self._tool(tools, "Разрезать", "S: разрезать в месте указателя",
                                       self.split)
        self.delete_button = self._tool(tools, "Удалить кусок", "Delete: убрать выбранный кусок",
                                        self.delete)
        self.undo_button = self._tool(tools, "Отменить", "Ctrl+Z", self.undo)
        self.redo_button = self._tool(tools, "Вернуть", "Ctrl+Y", self.redo)
        self.silence_box = QCheckBox("Обрезать молчание")
        self.silence_box.setToolTip(
            "Убирает паузы в речи. Звук игры не считается голосом. Выключите, чтобы вернуть.")
        self.silence_box.toggled.connect(self._toggle_silence)
        tools.addWidget(self.silence_box)
        self.pause_box = QDoubleSpinBox()
        self.pause_box.setRange(1.0, 10.0)
        self.pause_box.setSingleStep(0.5)
        self.pause_box.setDecimals(1)
        self.pause_box.setPrefix("паузы от ")
        self.pause_box.setSuffix(" с")
        self.pause_box.setValue(pause)
        self.pause_box.valueChanged.connect(self._pause_changed)
        tools.addWidget(self.pause_box)
        tools.addStretch()
        self.length_info = label("", "muted")
        self.length_info.setWordWrap(False)
        tools.addWidget(self.length_info)
        layout.addLayout(tools)

        self.timeline = TimelineWidget()
        self.timeline.low, self.timeline.high = self.low, self.high
        layout.addWidget(self.timeline)

        bottom = QHBoxLayout()
        self.save_button = QPushButton("Сохранить")
        self.save_button.setObjectName("primary")
        self.save_button.setToolTip("Заменяет файл этого клипа")
        self.save_button.clicked.connect(lambda: self.save(replace_original=True))
        self.copy_button = QPushButton("Сохранить как копию")
        self.copy_button.clicked.connect(lambda: self.save(replace_original=False))
        close_button = QPushButton("Закрыть")
        close_button.clicked.connect(self.close)
        for button in (self.save_button, self.copy_button, close_button):
            bottom.addWidget(button)
        self.status = label("Монтаж сохраняется сам: окно можно закрыть и вернуться позже.",
                            "muted")
        bottom.addWidget(self.status, 1)
        layout.addLayout(bottom)

        self._project_timer = QTimer(self)
        self._project_timer.setSingleShot(True)
        self._project_timer.setInterval(500)
        self._project_timer.timeout.connect(self.save_project)

        self.controls.changed.connect(self.preview.set_preset)
        self.controls.changed.connect(lambda _: self._project_timer.start())
        self.preview.source_changed.connect(self.controls.source.show_frame)
        self.preview.moved.connect(self.timeline.set_playhead)
        self.preview.playing_changed.connect(
            lambda playing: show_playing(self.play_button, playing))
        self.preview.screen.dragged.connect(self._dragged)
        self.preview.screen.zoomed.connect(self._zoomed)
        self.banner_box.toggled.connect(self._apply_banner)
        self.banner_box.toggled.connect(lambda _: self._project_timer.start())
        self.timeline.seeked.connect(self.preview.seek)
        self.timeline.peeked.connect(self.preview.show_source)
        self.timeline.edge_moved.connect(self.move_edge)
        self.timeline.selected.connect(lambda _: self._buttons())
        for keys, action in (("S", self.split), ("Ы", self.split), ("Delete", self.delete),
                             ("Ctrl+Z", self.undo), ("Ctrl+Y", self.redo),
                             ("Ctrl+Shift+Z", self.redo)):
            QShortcut(QKeySequence(keys), self).activated.connect(action)

        self.preview.set_preset(self.controls.preset)
        self._apply_banner()
        self._show_state()
        self._project_timer.stop()  # открытие окна проект не меняет
        self.preview.load(Path(self.clip["source_path"]))
        self._load_media()

    def present(self, beside: QWidget | None = None) -> None:
        """Показывает окно там же и такого же размера, как в прошлый раз.

        В первый раз — на весь экран того монитора, где открыта программа.
        """
        if self.isVisible():
            self.setWindowState(self.windowState() & ~Qt.WindowState.WindowMinimized)
        elif self._placed:
            self.show()
        else:
            if beside is not None:
                self.move(beside.screen().availableGeometry().topLeft())
            self.showMaximized()
        self.raise_()
        self.activateWindow()

    def _remember_place(self) -> None:
        geometry = bytes(self.saveGeometry().toBase64()).decode("ascii")
        try:
            self.settings.update(editor_geometry=geometry)
        except OSError:
            log.exception("Не удалось запомнить положение редактора")

    def _tool(self, row: QHBoxLayout, title: str, hint: str, action) -> QPushButton:
        button = QPushButton(title)
        button.setToolTip(hint)
        button.clicked.connect(lambda: action())
        row.addWidget(button)
        return button

    def _base(self) -> tuple[float, float]:
        return self.clip["source_start"], self.clip["source_duration"]

    @property
    def rendering(self) -> bool:
        return self._task is not None

    @property
    def reading(self) -> bool:
        """Фоновые чтения ещё идут: до их конца окно нельзя уничтожать."""
        return bool(self._media_task or self._silence_task or self.preview.busy)

    @property
    def segments(self) -> timeline.Segments:
        return self.history.state[0]

    def _ffmpeg(self) -> str | None:
        ffmpeg = find_tool("ffmpeg", self.settings.current.ffmpeg_dir)
        if not ffmpeg:
            self.status.setText("FFmpeg не найден. Укажите его папку в настройках.")
        return ffmpeg

    def _load_media(self) -> None:
        """Кадры и звуковая дорожка для таймлайна читаются в фоне."""
        ffmpeg = self._ffmpeg()
        ffprobe = find_tool("ffprobe", self.settings.current.ffmpeg_dir)
        if not ffmpeg or not ffprobe:
            return
        source, low, high, cancel = Path(self.clip["source_path"]), self.low, self.high, self._closing

        def job():
            info = probe(ffprobe, source)
            top = min(high + MARGIN_SECONDS, info.duration)
            try:
                return top, read_media(ffmpeg, info, low, top, cancel)
            except Cancelled:  # окно закрыли
                return None

        def done(result):
            self._media_task = None
            if self._closing.is_set():
                return
            top, media = result
            self.high = self.timeline.high = top
            self.timeline.set_media(*media)

        def failed(text):
            self._media_task = None
            if not self._closing.is_set():
                self.status.setText(text)

        self._media_task = run_in_background(job, done, failed)

    # --- монтаж

    def _show_state(self) -> None:
        segments, removed = self.history.state
        self.preview.stop()
        self.preview.segments = segments
        self.timeline.set_segments(segments)
        total = timeline.length(segments)
        self.preview.seek(self.timeline.playhead)
        self.controls.set_clip_length(total)
        self.length_info.setText(f"Длина клипа: {total:.1f} с")
        self.silence_box.blockSignals(True)
        self.silence_box.setChecked(bool(removed))
        self.silence_box.blockSignals(False)
        self._buttons()
        self._project_timer.start()

    def _buttons(self) -> None:
        self.delete_button.setEnabled(self.timeline.current >= 0 and len(self.segments) > 1)
        self.undo_button.setEnabled(self.history.can_undo)
        self.redo_button.setEnabled(self.history.can_redo)

    def _edit(self, segments: timeline.Segments, removed: timeline.Segments | None = None) -> None:
        if self.history.do((segments, self.history.state[1] if removed is None else removed)):
            self._show_state()

    def split(self) -> None:
        self._edit(timeline.split(self.segments, self.timeline.playhead))

    def delete(self) -> None:
        number = self.timeline.current
        if not 0 <= number < len(self.segments):
            self.status.setText("Сначала щёлкните по куску, который нужно убрать.")
            return
        rest = timeline.delete(self.segments, number)
        if rest == self.segments:
            self.status.setText("Это весь клип, удалить его целиком нельзя.")
            return
        self.timeline.current = -1
        self._edit(rest)

    def move_edge(self, number: int, left: bool, value: float) -> None:
        self.preview.peek = None
        self._edit(timeline.move_edge(self.segments, number, left, value, self.low, self.high))

    def undo(self) -> None:
        if self.history.undo():
            self._show_state()

    def redo(self) -> None:
        if self.history.redo():
            self._show_state()

    # --- молчание

    def _toggle_silence(self, on: bool) -> None:
        if not on:
            segments, removed = self.history.state
            self._edit(timeline.restore(segments, removed), ())
        elif self._voice is None:
            self._listen()
        else:
            self._cut_silence()

    def _pause_changed(self, _value: float) -> None:
        self._project_timer.start()
        if self.silence_box.isChecked() and self._voice is not None:
            self._cut_silence()

    def _listen(self) -> None:
        ffmpeg = self._ffmpeg()
        ffprobe = find_tool("ffprobe", self.settings.current.ffmpeg_dir)
        if self._silence_task or not ffmpeg or not ffprobe:
            return
        source, low, high, cancel = Path(self.clip["source_path"]), self.low, self.high, self._closing

        def job():
            info = probe(ffprobe, source)
            try:
                return silence.voice_activity(ffmpeg, info, low, high - low, cancel)
            except Cancelled:
                return []

        def done(heard):
            self._silence_task = None
            if self._closing.is_set():
                return
            self.silence_box.setEnabled(True)
            self._voice = (low, heard)
            if self.silence_box.isChecked():
                self._cut_silence()

        def failed(text):
            self._silence_task = None
            if self._closing.is_set():
                return
            self.silence_box.setEnabled(True)
            self.silence_box.setChecked(False)
            self.status.setText(f"Паузы не найдены: {text}")

        self.status.setText("Слушаю, где стример молчит…")
        self.silence_box.setEnabled(False)
        self._silence_task = run_in_background(job, done, failed)

    def _cut_silence(self) -> None:
        low, heard = self._voice
        segments, removed = self.history.state
        full = timeline.restore(segments, removed)  # при смене длины паузы считаем заново
        quiet = silence.silences(heard, low, self.pause_box.value()) if heard else []
        kept, cut = timeline.subtract(full, quiet)
        if cut:
            self.status.setText(
                f"Убрано пауз: {len(cut)}, это {timeline.length(cut):.1f} с.")
        else:
            self.status.setText("Таких долгих пауз в клипе нет.")
        self.timeline.current = -1
        self._edit(kept, cut)
        self.silence_box.blockSignals(True)
        self.silence_box.setChecked(bool(cut))
        self.silence_box.blockSignals(False)

    # --- кадр

    def _dragged(self, part: str, dx: float, dy: float) -> None:
        source = self.preview.source
        if source is not None:
            self._set_preset(studio_drag.drag(
                self.controls.preset, part, dx, dy, (source.width(), source.height())))

    def _zoomed(self, part: str, steps: float) -> None:
        self._set_preset(studio_drag.zoom(self.controls.preset, part, steps))

    def _set_preset(self, preset: Preset) -> None:
        self.controls.set_preset(preset)  # ползунки показывают то же, что сделала мышь
        self.preview.set_preset(preset)
        self._project_timer.start()

    def _apply_banner(self, *_) -> None:
        current = self.settings.current
        self.preview.player.banner_volume = current.banner_volume / 100
        self.preview.set_banner(
            current.banner_path if self.banner_box.isChecked() else "",
            Placement(current.banner_width / 100, current.banner_height / 100,
                      current.banner_x / 100, current.banner_y / 100),
            current.banner_moment / 100,
            keying_from_settings(current), float(current.banner_still_seconds),
        )

    # --- проект и сохранение клипа

    def project(self) -> dict:
        segments, removed = self.history.state
        return {
            "source": self.clip["source_path"], "base": list(self._base()),
            "segments": segments, "removed": removed, "preset": asdict(self.controls.preset),
            "banner": self.banner_box.isChecked(), "pause": self.pause_box.value(),
        }

    def save_project(self, clip_id: int | None = None) -> None:
        self._project_timer.stop()
        path = self.project_file if clip_id is None else timeline.project_path(
            self.database.path.parent, clip_id)
        try:
            timeline.save_project(path, self.project())
        except OSError as error:
            log.warning("Проект монтажа не сохранён: %s", error)
            self.status.setText(f"Проект не сохранён: {error}")

    def save(self, replace_original: bool) -> None:
        if self._task:
            return
        current = self.settings.current
        ffmpeg = self._ffmpeg()
        ffprobe = find_tool("ffprobe", current.ffmpeg_dir)
        if not ffmpeg or not ffprobe:
            return
        clip = self.database.get_clip(self.clip_id)  # клип могли переименовать или удалить
        if clip is None or not Path(clip["file_path"]).is_file():
            self.status.setText("Файл клипа удалён или перемещён, сохранить не во что.")
            return
        self.preview.stop()
        self.clip = clip
        preset, segments = self.controls.preset, self.segments
        with_banner = self.banner_box.isChecked()
        original = Path(clip["file_path"])
        rendered = original.with_name(f"{original.stem}.edit-{time.time_ns()}.mp4")
        source, slots, cancel = Path(clip["source_path"]), self.render_slots, self._cancel
        cancel.clear()

        def job():
            info = probe(ffprobe, source)
            banner = banner_from_settings(current, ffprobe) if with_banner else None
            try:
                with slots:  # клипы с эфира и редактор кодируют по очереди
                    export_clip(ffmpeg, ffprobe, info, segments[0][0], timeline.length(segments),
                                rendered, preset, current.encoder, cancel, banner=banner,
                                segments=segments, low_priority=True)
            except Cancelled:
                return None
            duration = probe(ffprobe, rendered).duration
            thumbnail = None
            if current.library_root:
                thumbnail = make_thumbnail(ffmpeg, rendered, duration, current.library_root)
            return duration, thumbnail, banner.description() if banner else None

        def done(result):
            if result is None:
                self._finished("Сохранение прервано.")
            else:
                self._rendered(rendered, replace_original, preset, segments, *result)

        self.status.setText("Сохраняю…")
        self.save_button.setEnabled(False)
        self.copy_button.setEnabled(False)
        self._task = workers.Task(job)
        self._task.signals.done.connect(done)
        self._task.signals.failed.connect(self._finished)
        workers.start(self._task)

    def _rendered(self, rendered: Path, replace_original: bool, preset: Preset,
                  segments: timeline.Segments, duration: float, thumbnail: str | None,
                  banner: dict | None) -> None:
        original = Path(self.clip["file_path"])
        target = original
        try:
            if replace_original:
                os.replace(rendered, original)
            else:
                number = 1
                while (target := original.with_name(f"{original.stem}_edit{number}.mp4")).exists():
                    number += 1
                os.rename(rendered, target)
        except OSError as error:
            rendered.unlink(missing_ok=True)
            self._finished(f"Не удалось записать файл, возможно, он открыт: {error}")
            return
        clip_id = self.clip_id
        if not replace_original:
            clip_id = self.database.copy_clip(
                str(original), str(target), duration, target.stat().st_size, banner, thumbnail)
        start = segments[0][0]
        self.database.update_render(
            clip_id, duration, target.stat().st_size, preset.name,
            json.dumps(asdict(preset), ensure_ascii=False), banner, thumbnail,
            start, round(segments[-1][1] - start, 2),
        )
        saved = self.database.get_clip(clip_id)
        if replace_original:
            self.clip = saved
            self.save_project()
        else:  # копия получает тот же проект со своими границами
            original_clip, self.clip = self.clip, saved
            self.save_project(clip_id)
            self.clip = original_clip
        self.result_path = target
        self._finished(f"Готово: {target.name}")
        self.saved.emit()

    def _finished(self, message: str) -> None:
        self._task = None
        self.save_button.setEnabled(True)
        self.copy_button.setEnabled(True)
        self.status.setText(message)

    def shutdown(self) -> None:
        """Прерывает кодирование и чтение: программа закрывается."""
        self._cancel.set()
        self._task = None
        self.close()

    def closeEvent(self, event) -> None:
        if self._task:  # крестик не прерывает запись на середине
            self.status.setText("Дождитесь конца сохранения.")
            event.ignore()
            return
        if self._project_timer.isActive():
            self.save_project()
        if self.isVisible():
            self._remember_place()
        self._closing.set()
        self.preview.save_volume()
        self.preview.stop()
        self.closed.emit(self.clip_id)
        super().closeEvent(event)
