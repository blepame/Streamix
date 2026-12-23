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
from dataclasses import asdict, replace
from pathlib import Path
from typing import NamedTuple

import numpy as np
from PySide6.QtCore import QByteArray, QEvent, QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QImage, QPalette
from PySide6.QtWidgets import (
    QAbstractSpinBox, QApplication, QCheckBox, QComboBox, QDoubleSpinBox, QFileDialog,
    QHBoxLayout, QLineEdit, QPushButton, QScrollArea, QSlider, QVBoxLayout, QWidget,
)

from streamix.analysis import silence
from streamix.analysis.sounds import SoundModelError
from streamix.clips import layers as tracks
from streamix.clips import overlays, preview, timeline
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
from streamix.ui import mixer, studio_drag, workers
from streamix.ui.compose import HEIGHT, WIDTH, Placement
from streamix.ui.editor import preset_from_json
from streamix.ui.frame_cache import FrameCache
from streamix.ui.frame_controls import FrameControls
from streamix.ui.layer_panel import LayerPanel
from streamix.ui.pages.common import label
from streamix.ui.preview import Preview, Screen, show_playing
from streamix.ui.tiktok_panel import run_in_background
from streamix.ui.timeline_widget import PEAK_STEP, TimelineWidget

log = logging.getLogger(__name__)

MARGIN_SECONDS = 60.0  # на столько клип можно растянуть за прежние края
PICTURE_SECONDS = 3.0  # столько сначала держится новая картинка
TEXT_SECONDS = 1.0     # и новая надпись
VK_S, VK_T, VK_Y, VK_Z = 0x53, 0x54, 0x59, 0x5A  # коды клавиш Windows, от раскладки не зависят
PLAY_WIDTH = 640       # предпросмотр меньше готового клипа: меньше нагрузка во время эфира
SCREEN = (162, 288)   # наименьший предпросмотр; дальше растёт вместе с окном
TALL = 900            # экран или окно ниже этого: таймлайн компактнее
SIDE_WIDTH = 520      # настройки кадра шире не нужны, всё остальное — предпросмотру


class Extras(NamedTuple):
    """Заголовок и баннер в монтаже: их тоже двигают на таймлайне и отменяют."""

    title: str
    title_start: float
    title_seconds: float  # 0 — до конца клипа
    banner: bool
    banner_moment: float  # доля клипа 0..1
    banner_seconds: float  # сколько показывать неподвижную картинку


def title_on(preset: Preset, moment: float) -> bool:
    end = preset.title_start + preset.title_seconds if preset.title_seconds else 1e9
    return preset.title_start - 1e-3 <= moment <= end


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
    picked = Signal(int)                 # щёлкнули по картинке или надписи дорожки

    def __init__(self):
        super().__init__()
        self.set_flexible(9 / 16, *SCREEN)
        self.setMinimumSize(*SCREEN)
        self.preset = Preset()
        self._part = ""
        self._last = QPointF()
        self.items_at = lambda: []       # [(номер слоя, QRectF в координатах кадра)] снизу вверх
        self.setMouseTracking(True)

    def _what(self, point: QPointF) -> str:
        """Слой дорожки лежит поверх кадра, поэтому проверяется первым."""
        for number, rect in reversed(self.items_at()):
            if rect.contains(point):
                return f"layer:{number}"
        return studio_drag.hit(self.preset, point.x(), point.y())

    def margin_color(self):
        return self.palette().color(QPalette.ColorRole.Window)  # поля в цвет темы, не чёрные

    def _frame(self, point: QPointF) -> QPointF:
        target = self.target()
        return (point - QPointF(target.topLeft())) * (WIDTH / max(target.width(), 1))

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._last = self._frame(event.position())
            self._part = self._what(self._last)
            if self._part.startswith("layer:"):
                self.picked.emit(int(self._part[6:]))

    def mouseMoveEvent(self, event):
        point = self._frame(event.position())
        if not self._part:
            part = self._what(point)
            self.setCursor(Qt.CursorShape.SizeVerCursor if part in ("divider", "title")
                           else Qt.CursorShape.OpenHandCursor)
            return
        moved, self._last = point - self._last, point
        self.dragged.emit(self._part, moved.x(), moved.y())

    def mouseReleaseEvent(self, _event):
        self._part = ""

    def wheelEvent(self, event):
        point = self._frame(event.position())
        part = self._what(point)
        self.zoomed.emit("video" if part == "divider" else part, event.angleDelta().y() / 120)
        event.accept()


class EditorPreview(Preview):
    """Предпросмотр по кускам монтажа; вместо ползунка времени — таймлайн."""

    moved = Signal(float)         # где идёт воспроизведение (время на ленте клипа)
    playing_changed = Signal(bool)

    def __init__(self, settings: SettingsManager):
        self.segments: timeline.Segments = ()
        self.layers: tracks.Layers = ()
        self.sounds: dict = {}  # путь -> прочитанный звук файла
        self.playhead = 0.0
        self.peek = None  # кадр исходника, который показывают вместо указателя (подрезка)
        self._played_from = 0.0
        self.paused = False
        self.closed = False
        self.main_muted = False  # звук самого клипа выключен на его дорожке
        super().__init__(settings)
        self.choose_button.hide()
        self.play_button.hide()  # кнопка «Играть» стоит в панели таймлайна
        self.time.hide()
        screen = DragScreen()
        screen.items_at = self.item_rects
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
        self._warm_timer = QTimer(self)  # пока мышью водят по таймлайну, FFmpeg не запускается
        self._warm_timer.setSingleShot(True)
        self._warm_timer.setInterval(150)
        self._warm_timer.timeout.connect(self._warm_up)

    @property
    def position(self) -> float:
        if not self.info or not self.segments:
            return 0.0
        moment = self.peek
        if moment is None:
            moment = timeline.source_time(self.segments, self.playhead)[1]
        return min(moment, max(self.info.duration - 0.1, 0))

    def redraw(self) -> None:
        preset = self.preset
        if preset.title and not title_on(preset, self.playhead):
            self.preset = replace(preset, title="")
        if isinstance(self.screen, DragScreen):
            self.screen.preset = self.preset
        banner = self.banner_image
        if self.banner and not self.playing:  # стоп-кадр: баннер только там, где он стоит
            start = timeline.length(self.segments) * self.moment
            if not start - 0.05 <= self.playhead <= start + self.banner.duration:
                self.banner_image = None
        try:
            super().redraw()
        finally:
            self.preset, self.banner_image = preset, banner

    def _shown_items(self) -> list:
        """[(номер, картинка, левый край, верх)] в размерах клипа — то, что видно сейчас."""
        moment = min(self.playhead, max(timeline.length(self.segments) - 0.05, 0.0))
        found = []
        for number, layer in tracks.visible(self.layers, moment):
            shown = overlays.picture(layer)
            if shown:
                found.append((number, *shown))
        return found

    def overlays(self) -> list:
        return [item[1:] for item in self._shown_items()]

    def item_rects(self) -> list:
        half = WIDTH / 1080
        return [(number, QRectF(x * half, y * half, image.width() * half, image.height() * half))
                for number, image, x, y in self._shown_items()]

    def set_preset(self, preset: Preset) -> None:
        if isinstance(self.screen, DragScreen):
            self.screen.preset = preset
        super().set_preset(preset)

    @property
    def playing(self) -> bool:
        return self.player.cancel is not None and not self.paused

    def toggle(self) -> None:
        """Пауза не останавливает чтение, поэтому продолжение мгновенное."""
        if self.paused:
            self.paused = False
            self.player.resume()
            show_playing(self.play_button, True)
            self.playing_changed.emit(True)
        elif self.playing:
            self.player.pause()
            self.paused = True
            if self._playing_frame:
                self.source = self._playing_frame
            show_playing(self.play_button, False)
            self.playing_changed.emit(False)
        else:
            self.play()

    def request_frame(self) -> None:
        cache = self.player.cache
        image = cache.frame(self.position) if cache and self.info else None
        if image is not None and self.preset.mode != "smart":  # кадр уже в памяти
            if self._task:
                self._again = True  # старое чтение не должно остаться на экране
            self.source = image
            self.source_changed.emit(image)
            self.redraw()
        else:
            super().request_frame()
        if self.info and not self._warm_timer.isActive():
            self._warm_timer.start()

    def set_banner(self, *args, **kwargs) -> None:
        if self.paused:  # баннер входит в запуск: продолжать старый нельзя
            self.stop()
        super().set_banner(*args, **kwargs)

    def seek(self, moment: float) -> None:
        self.peek = None
        playing = self.playing
        if self.paused:
            self.stop()
        self.playhead = moment
        if playing:
            self.play()
        else:
            self._warm_timer.stop()
            self.request_frame()

    def show_source(self, moment: float) -> None:
        self.stop()
        self.peek = moment
        self.request_frame()

    def _plan(self) -> tuple[list, float, float]:
        """(куски исходника от указателя, откуда по ленте, где на остатке стоит баннер)."""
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
        # баннер в самом начале или конце всё равно должен сыграть: хотя бы на кадр внутри
        frame = 1 / preview.FPS
        banner_at = min(max(total * self.moment, frame), max(total - 2 * frame, frame))
        return pieces, start, (banner_at - start) / max(rest, 0.1)

    def warm_again(self) -> None:
        """Заранее запущенное чтение заменяется кадрами из памяти."""
        if self.player.cancel is None:
            self.player.cool()
            self.warm_now()

    def warm_now(self) -> None:
        self._warm_timer.stop()
        self._warm_up()

    def _warm_up(self) -> None:
        ffmpeg = find_tool("ffmpeg", self.settings.current.ffmpeg_dir)
        if (self.closed or not ffmpeg or not self.info or not self.segments
                or self.peek is not None or self.player.cancel is not None):
            return
        self.player.width = PLAY_WIDTH
        self.player.warm(ffmpeg, self.info, self._plan()[0][0])

    def play(self) -> None:
        ffmpeg = find_tool("ffmpeg", self.settings.current.ffmpeg_dir)
        if not ffmpeg or not self.info or not self.segments:
            return
        self._warm_timer.stop()
        self.paused = False
        pieces, start, moment = self._plan()
        self.peek = None
        self._playing_frame, self._playing_banner = None, None
        self._played_from, self._shown = start, 0
        self.player.loop = False
        self.player.width = PLAY_WIDTH
        self.player.pieces = pieces
        self.player.mix_start = start
        self.player.mix = self._mix
        self.player.start(ffmpeg, self.info, pieces[0][0],
                          self.banner if 0 < moment < 1 else None, moment)
        show_playing(self.play_button, True)
        self.playing_changed.emit(True)

    def stop(self) -> None:
        was_playing = self.playing
        self.paused = False
        super().stop()
        if was_playing:
            self.playing_changed.emit(False)
        if self.info and not self.closed:
            self._warm_timer.start()

    def release(self) -> None:
        """Окно закрывается: ни одного FFmpeg не остаётся."""
        self.closed = True
        self._warm_timer.stop()
        self.stop()
        self.player.cool()
        self.player.cache = None  # память освобождается сразу

    def _mix(self, moment: float, chunk: bytes) -> bytes:
        if self.main_muted:
            chunk = bytes(len(chunk))
        return mixer.mix(chunk, moment, self.layers, self.sounds)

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
        self._cache_task = None
        self._sound_tasks: dict = {}  # путь -> (задача, что сделать по готовности)
        self._merge = ("", 0.0)       # какое действие ещё уточняется (тянут ползунок)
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
        state = (((round(start, 3), round(end, 3)),), (), ())
        banner = bool(json.loads(self.clip["banner_info"] or "null"))
        pause = 1.5
        self.main_muted = False
        moment = settings.current.banner_moment / 100
        seconds = float(settings.current.banner_still_seconds)
        if project:
            try:
                segments = timeline.clean(project["segments"], 0.0, 10 ** 7)
                removed = timeline.clean(project["removed"], 0.0, 10 ** 7)
                if segments:
                    state = (segments, removed, tracks.from_dicts(project.get("layers")))
                preset = preset_from_json(json.dumps(project["preset"]), preset)
                banner, pause = bool(project["banner"]), float(project["pause"])
                self.main_muted = bool(project.get("main_muted", False))
                moment = float(project.get("banner_moment", moment))
                seconds = float(project.get("banner_seconds", seconds))
            except (KeyError, TypeError, ValueError) as error:
                log.warning("Проект монтажа повреждён: %s", error)
        extras = Extras(preset.title, preset.title_start, preset.title_seconds,
                        banner and bool(settings.current.banner_path), moment, seconds)
        self.history = timeline.History((*state, extras))
        self._banner_applied = None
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
        self.layer_panel = LayerPanel()
        side.addWidget(self.layer_panel)
        side.addWidget(scroll, 1)
        self.banner_box = QCheckBox("С баннером (настраивается в Пресеты → Баннер)")
        self.banner_box.setChecked(extras.banner)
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
        self.delete_button = self._tool(tools, "Удалить", "Delete: убрать выбранный кусок видео или слой дорожки",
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
        tools.addSpacing(12)
        self._tool(tools, "+ Звук", "Музыка или звук из файла, с места указателя",
                   lambda: self.choose("sound"))
        self._tool(tools, "+ Картинка", "Картинка поверх кадра", lambda: self.choose("image"))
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
        self.controls.changed.connect(self._controls_changed)
        self.preview.source_changed.connect(self.controls.source.show_frame)
        self.preview.moved.connect(self.timeline.set_playhead)
        self.preview.playing_changed.connect(
            lambda playing: show_playing(self.play_button, playing))
        self.preview.screen.dragged.connect(self._dragged)
        self.preview.screen.zoomed.connect(self._zoomed)
        self.banner_box.toggled.connect(lambda on: self._edit_extras(banner=on))
        self.preview.banner_loaded.connect(lambda _: self._show_special())
        self.timeline.special_selected.connect(self.select_special)
        self.timeline.special_moved.connect(self._special_moved)
        self.timeline.seeked.connect(self.preview.seek)
        self.timeline.released.connect(self.preview.warm_now)
        self.timeline.peeked.connect(self.preview.show_source)
        self.timeline.edge_moved.connect(self.move_edge)
        self.timeline.selected.connect(self._video_selected)
        self.timeline.layer_selected.connect(self.select_layer)
        self.timeline.layers_changed.connect(self._edit_layers)
        self.timeline.files_dropped.connect(self.add_files)
        self.timeline.mute_toggled.connect(self.toggle_mute)
        self.preview.main_muted = self.timeline.main_muted = self.main_muted
        self.preview.screen.picked.connect(self.select_layer)
        self.layer_panel.changed.connect(self._layer_edited)
        # Enter — надпись набрана: пробел и клавиши монтажа снова работают.
        self.layer_panel.text.returnPressed.connect(self.layer_panel.text.clearFocus)
        QApplication.instance().installEventFilter(self)  # клавиши, см. eventFilter

        self.preview.set_preset(self.controls.preset)
        self._apply_banner()
        self._show_state()
        self._project_timer.stop()  # открытие окна проект не меняет
        self.preview.load(Path(self.clip["source_path"]))
        self._load_media()
        self._load_cache()
        for path in {layer.path for layer in self.layers if layer.kind == "sound"}:
            self._read_sound(path)

    def eventFilter(self, watched, event) -> bool:
        """Клавиши монтажа по их месту на клавиатуре: раскладка значения не имеет."""
        if (event.type() != QEvent.Type.KeyPress or not isinstance(watched, QWidget)
                or watched.window() is not self):
            return False
        if isinstance(watched, (QLineEdit, QAbstractSpinBox)):  # там печатают
            return False
        code, key = event.nativeVirtualKey(), event.key()
        modifiers = event.modifiers() & ~Qt.KeyboardModifier.KeypadModifier
        ctrl = Qt.KeyboardModifier.ControlModifier
        action = None
        if modifiers == Qt.KeyboardModifier.NoModifier:
            if code == VK_S:
                action = self.split
            elif code == VK_T:
                action = self.add_text
            elif key == Qt.Key.Key_Delete:
                action = self.delete
            elif not isinstance(watched, (QSlider, QComboBox)):  # им стрелки нужны самим
                step = {Qt.Key.Key_Left: -1 / preview.FPS, Qt.Key.Key_Right: 1 / preview.FPS,
                        Qt.Key.Key_Home: -1e6, Qt.Key.Key_End: 1e6}.get(key)
                if step is not None:
                    action = lambda: self.step(step)
        elif modifiers == ctrl:
            action = {VK_Z: self.undo, VK_Y: self.redo}.get(code)
        elif modifiers == ctrl | Qt.KeyboardModifier.ShiftModifier and code == VK_Z:
            action = self.redo
        if action is None:
            return False
        action()
        return True

    def step(self, seconds: float) -> None:
        """Указатель на кадр влево или вправо, Home и End — в начало и конец."""
        self.timeline.set_playhead(self.preview.playhead + seconds)
        self.preview.seek(self.timeline.playhead)
        self.preview.warm_now()

    def toggle_mute(self, group: str, track: int) -> None:
        if group == "main":
            self.main_muted = not self.main_muted
            self.preview.main_muted = self.timeline.main_muted = self.main_muted
            self.timeline.update()
            self._project_timer.start()
        else:
            self._merge = ("", 0.0)
            self._edit_layers(tracks.toggle_mute(self.layers, group, track))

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
        return bool(self._media_task or self._cache_task or self._silence_task
                    or self._sound_tasks or self.preview.busy)

    @property
    def segments(self) -> timeline.Segments:
        return self.history.state[0]

    @property
    def layers(self) -> tracks.Layers:
        return self.history.state[2]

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

    def _load_cache(self) -> None:
        """Кадры и звук окна читаются в память: после этого перемотка мгновенная."""
        ffmpeg = self._ffmpeg()
        ffprobe = find_tool("ffprobe", self.settings.current.ffmpeg_dir)
        if not ffmpeg or not ffprobe:
            return
        source, low, cancel = Path(self.clip["source_path"]), self.low, self._closing
        high, first = self.high + MARGIN_SECONDS, self.segments[0][0]

        def job():
            info = probe(ffprobe, source)
            cache = FrameCache(low, min(high, info.duration), PLAY_WIDTH)
            self.preview.player.cache = cache  # готовая часть годится сразу
            try:
                cache.load(ffmpeg, info, cancel, first)
            except Cancelled:
                pass

        def done(_result):
            self._cache_task = None
            if not cancel.is_set():
                self.status.setText("Предпросмотр готов: перемотка без задержки.")
                self.preview.warm_again()

        def failed(text):
            self._cache_task = None
            if not cancel.is_set():
                log.warning("Кадры в память не прочитаны: %s", text)

        self.status.setText("Готовлю быстрый предпросмотр…")
        self._cache_task = run_in_background(job, done, failed)

    # --- монтаж

    def _show_state(self) -> None:
        segments, removed = self.history.state[:2]
        self._apply_extras()
        if segments != self.preview.segments:  # другое видео: играть нужно заново
            self.preview.stop()
            self.preview.segments = segments
            self.timeline.set_segments(segments)
            self.preview.seek(self.timeline.playhead)
        total = timeline.length(segments)
        self._show_special()
        self._show_layers()
        self.controls.set_clip_length(total)
        self.length_info.setText(f"Длина клипа: {total:.1f} с")
        self.silence_box.blockSignals(True)
        self.silence_box.setChecked(bool(removed))
        self.silence_box.blockSignals(False)
        self._buttons()
        self._project_timer.start()

    def _show_layers(self) -> None:
        """Дорожки меняются на ходу: проигрывание не прерывается."""
        layers = self.layers
        current = self.timeline.current_layer
        if current >= len(layers):
            current = -1
        self.preview.layers = layers
        self.timeline.set_layers(layers, current)
        if current >= 0:
            self.timeline.current_special = ""
        self._show_panel()
        if not self.preview.playing:
            self.preview.redraw()

    @property
    def extras(self) -> Extras:
        return self.history.state[3]

    def _show_panel(self) -> None:
        """Свойства того, что выбрано: слоя или заголовка."""
        number = self.timeline.current_layer
        if 0 <= number < len(self.layers):
            self.layer_panel.show_layer(self.layers[number])
        elif self.timeline.current_special == "title" and self.extras.title:
            self.layer_panel.show_layer(tracks.Layer(
                "text", 0.0, 1.0, text=self.extras.title,
                size=self.controls.preset.title_size), "Заголовок")
        else:
            self.layer_panel.show_layer(None)

    def _show_special(self) -> None:
        extras, total = self.extras, timeline.length(self.segments)
        special = {}
        if extras.title:
            start = min(extras.title_start, max(total - 0.5, 0.0))
            size = min(extras.title_seconds or total, total - start)
            special["title"] = (start, size, extras.title, True)
        if extras.banner:
            banner = self.preview.banner
            still = banner is not None and banner.still
            size = extras.banner_seconds if still or banner is None else banner.duration
            name = Path(self.settings.current.banner_path).name
            special["banner"] = (extras.banner_moment * total, size,
                                 f"{name}: клип замирает на {size:.1f} с", still)
        self.timeline.set_special(special, self.timeline.current_special)

    def _apply_extras(self) -> None:
        """Переносит заголовок и баннер из монтажа в кадр и предпросмотр."""
        extras, preset = self.extras, self.controls.preset
        wanted = replace(preset, title=extras.title, title_start=extras.title_start,
                         title_seconds=extras.title_seconds).normalized()
        if wanted != preset:
            self.controls.set_preset(wanted)
            self.preview.set_preset(wanted)
        self.banner_box.blockSignals(True)
        self.banner_box.setChecked(extras.banner)
        self.banner_box.blockSignals(False)
        if (extras.banner, extras.banner_moment, extras.banner_seconds) != self._banner_applied:
            self._apply_banner()

    def _edit_extras(self, merge: str = "", **values) -> None:
        state = (*self.history.state[:3], self.extras._replace(**values))
        if state == self.history.state:
            return
        now = time.monotonic()
        if merge and merge == self._merge[0] and now - self._merge[1] < 1.0:
            self.history.amend(state)
        else:
            self.history.do(state)
        self._merge = (merge, now)
        self._apply_extras()
        self._show_special()
        self._show_panel()
        self._buttons()
        self.preview.redraw()
        self._project_timer.start()

    def _controls_changed(self, preset: Preset) -> None:
        self._project_timer.start()
        changed = (preset.title, preset.title_start, preset.title_seconds)
        if changed != self.extras[:3]:  # заголовок меняли слева: таймлайн повторяет
            self._edit_extras("controls", title=preset.title, title_start=preset.title_start,
                              title_seconds=preset.title_seconds)
        else:
            self._show_panel()

    def select_special(self, name: str) -> None:
        self.timeline.current, self.timeline.current_layer = -1, -1
        self.timeline.current_special = name
        self._show_layers()
        self._buttons()
        if name == "banner":
            self.status.setText("Баннер тяните по таймлайну; Delete убирает его из клипа.")

    def _special_moved(self, name: str, start: float, size: float) -> None:
        total = timeline.length(self.segments)
        self._merge = ("", 0.0)
        if name == "banner":
            values = {"banner_moment": round(min(max(start / total, 0.0), 1.0), 4)}
            if self.preview.banner is not None and self.preview.banner.still:
                values["banner_seconds"] = round(min(max(size, 0.5), 30.0), 1)
            self._edit_extras(**values)
        else:  # дотянули до конца клипа — значит, до конца, даже если клип удлинят
            seconds = 0.0 if start + size >= total - 0.05 else round(min(size, 60.0), 2)
            self._edit_extras(title_start=round(start, 2), title_seconds=seconds)

    def _buttons(self) -> None:
        self.delete_button.setEnabled(
            bool(self.timeline.current_special) or self.timeline.current_layer >= 0
            or (self.timeline.current >= 0 and len(self.segments) > 1))
        self.undo_button.setEnabled(self.history.can_undo)
        self.redo_button.setEnabled(self.history.can_redo)

    def _edit(self, segments: timeline.Segments, removed: timeline.Segments | None = None) -> None:
        self._merge = ("", 0.0)
        removed = self.history.state[1] if removed is None else removed
        if self.history.do((segments, removed, self.layers, self.extras)):
            self._show_state()

    def _edit_layers(self, layers: tracks.Layers, merge: str = "") -> None:
        """merge — имя действия, которое тянется: «Отменить» вернёт его целиком."""
        state = (*self.history.state[:2], layers, self.extras)
        if state == self.history.state:
            return
        now = time.monotonic()
        if merge and merge == self._merge[0] and now - self._merge[1] < 1.0:
            self.history.amend(state)
        else:
            self.history.do(state)
        self._merge = (merge, now)
        self._show_layers()
        self._buttons()
        self._project_timer.start()

    def split(self) -> None:
        number = self.timeline.current_layer
        if number >= 0:
            self._edit_layers(tracks.split(self.layers, number, self.timeline.playhead))
        else:
            self._edit(timeline.split(self.segments, self.timeline.playhead))

    def delete(self) -> None:
        special = self.timeline.current_special
        if special:
            self.timeline.current_special = ""
            self._edit_extras(**({"title": ""} if special == "title" else {"banner": False}))
            return
        number = self.timeline.current_layer
        if number >= 0:
            layers = tracks.remove(self.layers, number)
            self.timeline.current_layer = -1
            self._edit_layers(layers)
            return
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
        self._merge = ("", 0.0)
        if self.history.undo():
            self.timeline.current_layer = -1  # номера слоёв могли смениться
            self._show_state()

    def redo(self) -> None:
        self._merge = ("", 0.0)
        if self.history.redo():
            self.timeline.current_layer = -1
            self._show_state()

    # --- дорожки

    def select_layer(self, number: int) -> None:
        self.timeline.current_layer = number
        self.timeline.current_special = ""
        if number >= 0:
            self.timeline.current = -1
        self._show_layers()
        self._buttons()

    def _video_selected(self, _number: int) -> None:
        self.timeline.current_layer = -1
        self.timeline.current_special = ""
        self._show_layers()
        self._buttons()

    def _layer_edited(self, field: str, value) -> None:
        if self.timeline.current_special == "title":
            if field == "size":
                self._set_preset(replace(self.controls.preset, title_size=value).normalized())
            elif value.strip():  # пустое поле, пока перепечатывают, заголовок не убирает
                self._edit_extras("title", title=" ".join(value.split()))
            return
        number = self.timeline.current_layer
        if 0 <= number < len(self.layers):
            layer = replace(self.layers[number], **{field: value}).normalized()
            layers = self.layers[:number] + (layer,) + self.layers[number + 1:]
            self._edit_layers(layers, f"{field}:{number}")

    def _place(self, layer: tracks.Layer) -> None:
        layers, number = tracks.add(self.layers, layer)
        self.timeline.current, self.timeline.current_layer = -1, number
        self._edit_layers(layers)

    def choose(self, kind: str) -> None:
        types = tracks.SOUND_TYPES if kind == "sound" else tracks.IMAGE_TYPES
        title = "Звук или музыка" if kind == "sound" else "Картинка"
        masks = " ".join(f"*{suffix}" for suffix in types)
        paths, _ = QFileDialog.getOpenFileNames(self, title, "", f"{title} ({masks})")
        if paths:
            self.add_files(paths, self.timeline.playhead, 0)

    def add_files(self, paths: list[str], moment: float, track: int = 0,
                  sound_track: int = 0) -> None:
        total = timeline.length(self.segments)
        moment = min(moment, max(total - tracks.MIN_LENGTH, 0.0))
        for path in paths:
            suffix = Path(path).suffix.lower()
            if suffix in tracks.IMAGE_TYPES:
                layer = tracks.Layer("image", moment,
                                     max(min(PICTURE_SECONDS, total - moment), 1.0),
                                     track, path=path, y=0.3)
                if overlays.picture(layer) is None:
                    self.status.setText(f"Картинка не открывается: {Path(path).name}")
                else:
                    self._place(layer)
            elif suffix in tracks.SOUND_TYPES:
                self._read_sound(path, lambda samples, path=path: self._add_sound(
                    path, samples, moment, sound_track))

    def _add_sound(self, path: str, samples, moment: float, track: int) -> None:
        full = len(samples) / mixer.RATE
        room = max(timeline.length(self.segments) - moment, tracks.MIN_LENGTH)
        self._place(tracks.Layer("sound", moment, min(full, room), track, path=path, full=full))
        self.status.setText(f"Добавлено: {Path(path).name}")

    def _read_sound(self, path: str, then=None) -> None:
        """Звук файла читается в фоне один раз; потом then получает отсчёты."""
        samples = self.preview.sounds.get(path)
        if samples is not None:
            if then:
                then(samples)
            return
        if path in self._sound_tasks:
            if then:
                self._sound_tasks[path][1].append(then)
            return
        ffmpeg = self._ffmpeg()
        if not ffmpeg:
            return
        cancel, waiting = self._closing, [then] if then else []

        def job():
            try:
                return mixer.decode(ffmpeg, path, cancel)
            except Cancelled:
                return None

        def done(result):
            self._sound_tasks.pop(path, None)
            if result is None or cancel.is_set():
                return
            self.preview.sounds[path] = result
            for action in waiting:
                action(result)

        def failed(text):
            self._sound_tasks.pop(path, None)
            if not cancel.is_set():
                self.status.setText(f"Звук не добавлен: {text}")

        self.status.setText(f"Читаю звук: {Path(path).name}…")
        self._sound_tasks[path] = (None, waiting)
        self._sound_tasks[path] = (run_in_background(job, done, failed), waiting)

    def add_text(self) -> None:
        """T: надпись с того места, где стоит указатель."""
        total = timeline.length(self.segments)
        moment = min(self.timeline.playhead, max(total - 1.0, 0.0))
        self._place(tracks.Layer("text", moment, max(min(TEXT_SECONDS, total - moment), 1.0),
                                 text="Текст", y=0.3, size=1.0))
        self.layer_panel.text.setFocus()
        self.layer_panel.text.selectAll()

    # --- молчание

    def _toggle_silence(self, on: bool) -> None:
        if not on:
            segments, removed = self.history.state[:2]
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
        segments, removed = self.history.state[:2]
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
        if part.startswith("layer:"):
            number = int(part[6:])
            if 0 <= number < len(self.layers):
                layer = self.layers[number]
                layer = replace(layer, x=layer.x + dx / WIDTH, y=layer.y + dy / HEIGHT).normalized()
                self._edit_layers(
                    self.layers[:number] + (layer,) + self.layers[number + 1:], f"move:{number}")
            return
        source = self.preview.source
        if source is not None:
            self._set_preset(studio_drag.drag(
                self.controls.preset, part, dx, dy, (source.width(), source.height())))

    def _zoomed(self, part: str, steps: float) -> None:
        if part.startswith("layer:"):
            number = int(part[6:])
            if 0 <= number < len(self.layers):
                self.select_layer(number)
                self._layer_edited("size", self.layers[number].size * 1.06 ** steps)
            return
        self._set_preset(studio_drag.zoom(self.controls.preset, part, steps))

    def _set_preset(self, preset: Preset) -> None:
        self.controls.set_preset(preset)  # ползунки показывают то же, что сделала мышь
        self.preview.set_preset(preset)
        self._project_timer.start()

    def _apply_banner(self, *_) -> None:
        current, extras = self.settings.current, self.extras
        self._banner_applied = (extras.banner, extras.banner_moment, extras.banner_seconds)
        self.preview.player.banner_volume = current.banner_volume / 100
        self.preview.set_banner(
            current.banner_path if extras.banner else "",
            Placement(current.banner_width / 100, current.banner_height / 100,
                      current.banner_x / 100, current.banner_y / 100),
            extras.banner_moment,
            keying_from_settings(current), extras.banner_seconds,
        )

    # --- проект и сохранение клипа

    def project(self) -> dict:
        segments, removed, layers, extras = self.history.state
        return {
            "source": self.clip["source_path"], "base": list(self._base()),
            "segments": segments, "removed": removed, "preset": asdict(self.controls.preset),
            "layers": tracks.to_dicts(layers), "main_muted": self.main_muted,
            "banner": extras.banner, "pause": self.pause_box.value(),
            "banner_moment": extras.banner_moment, "banner_seconds": extras.banner_seconds,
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
        if self._sound_tasks:
            self.status.setText("Подождите: ещё читается звук дорожки.")
            return
        preset, segments, layers = self.controls.preset, self.segments, self.layers
        extras = self.extras
        with_banner = extras.banner
        original = Path(clip["file_path"])
        rendered = original.with_name(f"{original.stem}.edit-{time.time_ns()}.mp4")
        source, slots, cancel = Path(clip["source_path"]), self.render_slots, self._cancel
        mute_main = self.main_muted
        cancel.clear()

        def job():
            info = probe(ffprobe, source)
            banner = None
            if with_banner:
                banner = replace(banner_from_settings(current, ffprobe),
                                 moment=extras.banner_moment, still_seconds=extras.banner_seconds)
            try:
                with slots:  # клипы с эфира и редактор кодируют по очереди
                    export_clip(ffmpeg, ffprobe, info, segments[0][0], timeline.length(segments),
                                rendered, preset, current.encoder, cancel, banner=banner,
                                segments=segments, low_priority=True, layers=layers,
                                mute_main=mute_main)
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

    def _fit(self) -> None:
        screen = self.screen().availableGeometry().height()
        self.timeline.set_compact(min(screen, self.height()) < TALL)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._fit()

    def showEvent(self, event) -> None:
        self._fit()  # до показа: иначе окно встанет выше экрана
        super().showEvent(event)

    def moveEvent(self, event) -> None:  # переехали на другой монитор
        super().moveEvent(event)
        self._fit()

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
        QApplication.instance().removeEventFilter(self)
        self.preview.save_volume()
        self.preview.release()
        self.closed.emit(self.clip_id)
        super().closeEvent(event)
