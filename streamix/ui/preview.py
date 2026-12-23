"""Предпросмотр пресета и баннера: стоп-кадр, воспроизведение и выделение камеры."""

import logging
import threading
import time
from collections import deque
from dataclasses import replace
from itertools import chain
from pathlib import Path

from PySide6.QtCore import QObject, QPointF, QRect, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (
    QIcon, QIconEngine, QImage, QKeySequence, QPainter, QPalette, QPen, QPixmap, QPolygonF,
    QShortcut,
)
from PySide6.QtWidgets import (
    QApplication, QFileDialog, QHBoxLayout, QLabel, QPushButton, QRubberBand, QSizePolicy, QSlider,
    QStyle, QStyleOptionSlider, QVBoxLayout, QWidget,
)

from streamix.clips import preview, smart
from streamix.clips.banner import Banner, Keying
from streamix.clips.presets import Preset
from streamix.core.environment import find_tool
from streamix.core.settings import SettingsManager
from streamix.media.probe import MediaInfo, probe
from streamix.media.runner import Cancelled
from streamix.ui import workers
from streamix.ui.audio_out import RATE, AudioError, AudioOutput, scale_volume
from streamix.ui.compose import Placement, compose, image_from_rgb, placeholder
from streamix.ui.pages.common import label

log = logging.getLogger(__name__)

class _PlayIcon(QIconEngine):
    """Треугольник или две полоски. Рисуются сами: у символов из шрифта пропорции и высота
    строки разные, и кнопка меняла размер. Цвет берётся из палитры текущей темы."""

    def __init__(self, paused: bool):
        super().__init__()
        self.paused = paused

    def paint(self, painter, rect, mode, _state):
        group = (QPalette.ColorGroup.Disabled if mode == QIcon.Mode.Disabled
                 else QPalette.ColorGroup.Active)
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QApplication.palette().color(group, QPalette.ColorRole.ButtonText))
        side = min(rect.width(), rect.height())
        center = QRectF(rect).center()
        height, width = side * 0.8, side * 0.7  # равносторонний треугольник чуть уже высоты
        left, top = center.x() - width / 2, center.y() - height / 2
        if self.paused:
            bar = width * 0.34
            painter.drawRect(QRectF(left, top, bar, height))
            painter.drawRect(QRectF(left + width - bar, top, bar, height))
        else:
            painter.drawPolygon(QPolygonF([
                QPointF(left, top), QPointF(left + width, center.y()), QPointF(left, top + height),
            ]))
        painter.restore()

    def pixmap(self, size, mode, state):
        picture = QPixmap(size)
        picture.fill(Qt.GlobalColor.transparent)
        painter = QPainter(picture)
        self.paint(painter, QRect(0, 0, size.width(), size.height()), mode, state)
        painter.end()
        return picture

    def clone(self):
        return _PlayIcon(self.paused)


def show_playing(button: QPushButton, playing: bool) -> None:
    """Кнопка «Играть / Пауза» одного размера в обоих состояниях."""
    if not button.property("play_sized"):
        button.setProperty("play_sized", True)
        button.setIconSize(QSize(12, 12))
        button.setText("Играть")
        button.setIcon(QIcon(_PlayIcon(False)))
        button.ensurePolished()
        button.setMinimumWidth(button.sizeHint().width())
    button.setText("Пауза" if playing else "Играть")
    button.setIcon(QIcon(_PlayIcon(playing)))


VIDEO_FILTER = "Видео (*.mp4 *.mkv *.mov *.avi *.webm *.ts *.flv);;Все файлы (*)"
SAMPLE_SECONDS = 10.0
MAIN_WIDTH, BANNER_WIDTH = 960, 540  # половина от 1920×1080
AUDIO_DEPTH = 4  # кусков звука в очереди; картинка задерживается на столько же кадров


def corner_color(data: bytes, width: int, height: int) -> str:
    """#rrggbb, если все четыре угла кадра RGBA одного непрозрачного цвета, иначе пусто."""
    colors = []
    for x, y in ((2, 2), (width - 3, 2), (2, height - 3), (width - 3, height - 3)):
        index = (min(max(y, 0), height - 1) * width + min(max(x, 0), width - 1)) * 4
        red, green, blue, alpha = data[index:index + 4]
        if alpha < 250:
            return ""
        colors.append((red, green, blue))
    if any(max(abs(a - b) for a, b in zip(color, colors[0])) > 24 for color in colors):
        return ""
    red, green, blue = (round(sum(part) / 4) for part in zip(*colors))
    return f"#{red:02x}{green:02x}{blue:02x}"


class RegionLabel(QLabel):
    """Исходный кадр, на котором мышью выделяется прямоугольник."""

    selected = Signal(float, float, float, float)  # левый край, верх, ширина, высота (доли)

    def __init__(self):
        super().__init__()
        self.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        self._band = QRubberBand(QRubberBand.Shape.Rectangle, self)
        self._origin = None
        self._region = None  # выбранная область в долях кадра
        self.show_frame(placeholder())  # выделять можно и без видео

    def set_region(self, left: float, top: float, width: float, height: float) -> None:
        self._region = (left, top, width, height)
        self.update()

    def paintEvent(self, event):
        super().paintEvent(event)
        if self._region is None:
            return
        left, top, width, height = self._region
        painter = QPainter(self)
        painter.setPen(QPen(self.palette().highlight().color(), 2))
        painter.drawRect(QRectF(
            left * self.width(), top * self.height(),
            width * self.width(), height * self.height(),
        ).adjusted(1, 1, -1, -1))

    def show_frame(self, image: QImage) -> None:
        self.setPixmap(QPixmap.fromImage(image).scaledToWidth(
            440, Qt.TransformationMode.SmoothTransformation
        ))
        self.setFixedSize(self.pixmap().size())

    def mousePressEvent(self, event):
        if not self.pixmap().isNull():
            self._origin = event.position().toPoint()
            self._band.setGeometry(QRect(self._origin, QSize()))
            self._band.show()

    def mouseMoveEvent(self, event):
        if self._origin:
            self._band.setGeometry(QRect(self._origin, event.position().toPoint()).normalized())

    def mouseReleaseEvent(self, event):
        if not self._origin:
            return
        self._origin = None
        self._band.hide()
        frame = QRect(0, 0, self.pixmap().width(), self.pixmap().height())
        area = self._band.geometry().intersected(frame)
        if area.width() >= 10 and area.height() >= 10:
            self.selected.emit(
                area.x() / frame.width(), area.y() / frame.height(),
                area.width() / frame.width(), area.height() / frame.height(),
            )


class Screen(QWidget):
    """Показывает кадр со сглаживанием и с учётом масштаба экрана Windows."""

    def __init__(self):
        super().__init__()
        self.image: QImage | None = None
        self.aspect = 0.0  # ширина / высота, если экран растягивается вместе с окном
        self.setFixedSize(304, 540)

    def set_flexible(self, aspect: float, width: int, tallest: int) -> None:
        """Экран следует размеру окна: кадр вписывается с сохранением пропорций."""
        self.aspect = aspect
        self._hint = QSize(min(width, round(tallest * aspect)), min(round(width / aspect), tallest))
        self.setMinimumSize(320, max(round(320 / aspect), 120))
        self.setMaximumSize(16777215, 16777215)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.updateGeometry()

    def sizeHint(self) -> QSize:
        return self._hint if self.aspect else super().sizeHint()

    def margin_color(self):
        """Чем закрыты поля вокруг кадра других пропорций."""
        return Qt.GlobalColor.black

    def show_image(self, image: QImage) -> None:
        self.image = image
        self.update()

    def target(self) -> QRect:
        """Где внутри виджета лежит кадр."""
        if not self.aspect:
            return self.rect()
        width = min(self.width(), round(self.height() * self.aspect))
        height = round(width / self.aspect)
        return QRect((self.width() - width) // 2, (self.height() - height) // 2, width, height)

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        if self.image is not None:
            target = self.target()
            if self.aspect:  # вписываем с чёрными полями, а не растягиваем
                painter.fillRect(self.rect(), self.margin_color())
            painter.drawImage(target, self.image)


def space_toggles(widget: QWidget, action) -> QShortcut:
    """Пробел — пауза и продолжение, на какой бы кнопке или ползунке окна ни был фокус."""
    shortcut = QShortcut(QKeySequence(Qt.Key.Key_Space), widget)
    shortcut.setAutoRepeat(False)  # удержание не должно мигать паузой
    shortcut.activated.connect(action)
    return shortcut


class SeekSlider(QSlider):
    """Шкала видео или громкости: щелчок переносит ползунок под курсор, дальше его можно тянуть."""

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            option = QStyleOptionSlider()
            self.initStyleOption(option)
            style, control = self.style(), QStyle.ComplexControl.CC_Slider
            groove = style.subControlRect(
                control, option, QStyle.SubControl.SC_SliderGroove, self
            )
            handle = style.subControlRect(
                control, option, QStyle.SubControl.SC_SliderHandle, self
            )
            point = event.position().toPoint()
            if not handle.contains(point):
                self.setValue(QStyle.sliderValueFromPosition(
                    self.minimum(), self.maximum(),
                    point.x() - groove.x() - handle.width() // 2,
                    max(groove.width() - handle.width(), 1), option.upsideDown,
                ))
        super().mousePressEvent(event)  # ползунок уже под курсором: начинается перетаскивание


def follow_clicks(slider: QSlider, seek) -> None:
    """Щелчок по шкале и стрелки перематывают сразу; перетаскивание — после отпускания."""
    def acted(action: int) -> None:
        if action != QSlider.SliderAction.SliderMove.value:
            QTimer.singleShot(0, seek)  # значение ползунка обновится после сигнала

    slider.actionTriggered.connect(acted)


class Warm:
    """Заранее запущенные чтения куска: проигрывание начинается без ожидания FFmpeg."""

    def __init__(self, ffmpeg: str, info: MediaInfo, piece: tuple, width: int, open_audio,
                 cache=None):
        self.cache = cache
        self.open_audio = open_audio
        self.output = None  # устройство звука тоже открывается заранее
        self.key = (str(info.path), piece, width)
        self.cancel = threading.Event()  # потом он же становится меткой запуска
        self.sounds: list = []
        self._result = None
        self._thread = threading.Thread(
            target=self._open, args=(ffmpeg, info, piece, width), daemon=True)
        self._thread.start()

    def _open(self, ffmpeg, info, piece, width) -> None:
        begin, length = piece
        try:
            self.output = self.open_audio()
        except AudioError:
            pass  # проигрывание попробует ещё раз и скажет, что звука нет
        try:
            ready = self.cache.piece(begin, length, info.has_audio) if self.cache else None
            if ready:
                self.sounds.extend(ready)
                self._result = ready
                return
            video = preview.frames(ffmpeg, info, begin, length, width, self.cancel)
            self.sounds.append(video)
            audio = iter(())
            if info.has_audio:
                audio = preview.audio_chunks(ffmpeg, info, begin, length, RATE, self.cancel)
                self.sounds.append(audio)
            frame, chunk = next(video, None), next(audio, None)
            self._result = (chain([frame] if frame else [], video),
                            chain([chunk] if chunk else [], audio))
        except Exception as error:  # поднимется в потоке проигрывания
            self._result = error

    def take(self):
        """(картинка, звук) куска; ждёт, если запуск ещё идёт."""
        self._thread.join()
        if isinstance(self._result, BaseException):
            raise self._result
        return self._result

    def discard(self) -> None:
        self.cancel.set()
        self._thread.join(timeout=10)
        for chunks in self.sounds:
            getattr(chunks, "close", lambda: None)()
        if self.output is not None:
            self.output.close()
            self.output = None


class Player(QObject):
    """Проигрывает образец в своём потоке по кругу: клип, пауза с баннером, продолжение.

    Когда есть звук, темп задаёт звуковое устройство, поэтому картинка с ним не расходится.
    """

    frame = Signal(object, object, object)  # метка запуска, кадр клипа, кадр баннера или None
    failed = Signal(object, str)
    warning = Signal(object, str)
    finished = Signal(object)

    def __init__(self, open_audio=AudioOutput):
        super().__init__()
        self.open_audio = open_audio
        self.volume = 0.6         # громкость предпросмотра
        self.banner_volume = 1.0  # настройка баннера, как в готовом клипе
        self.loop = True
        self.sample_seconds = SAMPLE_SECONDS
        self.restart_from = None  # (начало, длительность) со второго круга, иначе как первый
        self.width = MAIN_WIDTH
        self.pieces = None        # [(начало, длительность)] подряд один раз, вместо одного отрезка
        self.mix = None           # (секунда клипа, порция звука) -> порция с дорожками, для pieces
        self.mix_start = 0.0      # с какой секунды клипа начинаются pieces
        self.cancel = None
        self._thread = None
        self._warm: Warm | None = None
        self.cache = None  # FrameCache: кадры и звук в памяти, тогда FFmpeg не нужен
        self._paused = threading.Event()

    def warm(self, ffmpeg: str, info: MediaInfo, piece: tuple) -> None:
        """Готовит запуск с этого куска заранее."""
        if self._warm and self._warm.key == (str(info.path), piece, self.width):
            return
        self.cool()
        self._warm = Warm(ffmpeg, info, piece, self.width, self.open_audio, self.cache)

    def cool(self) -> None:
        if self._warm:
            self._warm.discard()
            self._warm = None

    def pause(self) -> None:
        self._paused.set()

    def resume(self) -> None:
        self._paused.clear()

    def start(self, ffmpeg: str, info: MediaInfo | None, begin: float,
              banner: Banner | None, moment: float) -> None:
        self.stop()
        warm, self._warm = self._warm, None
        if warm and not (self.pieces and info
                         and warm.key == (str(info.path), self.pieces[0], self.width)):
            warm.discard()
            warm = None
        self.cancel = warm.cancel if warm else threading.Event()
        self._thread = threading.Thread(
            target=self._run, args=(self.cancel, ffmpeg, info, begin, banner, moment, warm),
            daemon=True,
        )
        self._thread.start()

    def stop(self) -> None:
        if self.cancel:
            self.cancel.set()
            self._thread.join(timeout=10)
        self.cancel = self._thread = None
        self._paused.clear()

    def _run(self, cancel, ffmpeg, info, begin, banner, moment, warm=None) -> None:
        silence = bytes(RATE // preview.FPS * 4)
        due = time.monotonic()
        waiting: deque = deque()  # кадры ждут, пока дойдёт очередь их звука
        sounds: list = []
        seconds, restart_from = self.sample_seconds, self.restart_from
        ready = None
        if warm:
            warm._thread.join()
            ready, warm.output = warm.output, None
        try:
            output = ready or self.open_audio()
        except AudioError as error:
            output = None
            self.warning.emit(cancel, str(error))

        def track(media, start, length):
            if output is None or media is None or not media.has_audio:
                return iter(())
            chunks = preview.audio_chunks(ffmpeg, media, start, length, RATE, cancel)
            sounds.append(chunks)
            return chunks

        def show(main, advert, sound: bytes, volume: float) -> None:
            nonlocal due, output
            if self._paused.is_set():
                if output is not None:
                    getattr(output, "pause", lambda: None)()
                while self._paused.is_set():
                    if cancel.wait(0.01):
                        raise Cancelled()
                if output is not None:
                    getattr(output, "resume", lambda: None)()
                due = time.monotonic()
            if output is not None:
                try:
                    output.write(scale_volume(sound, volume), cancel, AUDIO_DEPTH)
                except AudioError as error:
                    output.close()
                    output = None
                    self.warning.emit(cancel, str(error))
                else:
                    waiting.append((main, advert))
                    if len(waiting) > AUDIO_DEPTH:
                        self.frame.emit(cancel, *waiting.popleft())
                    if cancel.is_set():
                        raise Cancelled()
                    return
            self.frame.emit(cancel, main, advert)
            due = max(due + 1 / preview.FPS, time.monotonic() - 0.2)
            if cancel.wait(max(due - time.monotonic(), 0)):
                raise Cancelled()

        def play_banner(still) -> None:
            if banner:
                audio = track(banner.info, 0, banner.duration)
                for advert in preview.frames(ffmpeg, banner.info, 0, banner.duration,
                                             BANNER_WIDTH, cancel, banner):
                    show(still, advert, next(audio, silence), self.volume * self.banner_volume)

        def open_piece(piece):
            """Запущенные чтения картинки и звука куска: первые порции уже получены."""
            begin, length = piece
            ready = self.cache.piece(begin, length, info.has_audio) if self.cache else None
            if ready:
                sounds.extend(ready)
                video, audio = ready
                return video, audio if output is not None else iter(())
            video = preview.frames(ffmpeg, info, begin, length, self.width, cancel)
            sounds.append(video)
            audio = track(info, begin, length)
            frame, chunk = next(video, None), next(audio, None)
            return (chain([frame] if frame else [], video),
                    chain([chunk] if chunk else [], audio))

        def play_pieces(pieces) -> None:
            total = sum(length for _begin, length in pieces)
            cut = max(round(total * moment * preview.FPS), 1)
            if warm:
                sounds.extend(warm.sounds)
                video, audio = warm.take()
                opened = (video, audio if output is not None else iter(()))
            else:
                opened = open_piece(pieces[0])
            shown = 0
            for number in range(len(pieces)):
                video, audio = opened
                ahead: list = []
                worker = None
                if number + 1 < len(pieces):  # следующий кусок запускается заранее: без паузы
                    def prepare(piece=pieces[number + 1], result=ahead):
                        try:
                            result.append(open_piece(piece))
                        except Exception as error:  # поднимется в основном потоке
                            result.append(error)

                    worker = threading.Thread(target=prepare, daemon=True)
                    worker.start()
                try:
                    for main in video:
                        sound = next(audio, silence)
                        if self.mix and output is not None:
                            sound = self.mix(self.mix_start + shown / preview.FPS, sound)
                        show(main, None, sound, self.volume)
                        shown += 1
                        if shown == cut:
                            play_banner(main)
                finally:
                    if worker:
                        worker.join()
                if worker:
                    opened = ahead[0]
                    if isinstance(opened, BaseException):
                        raise opened
            while waiting and not cancel.wait(1 / preview.FPS):
                self.frame.emit(cancel, *waiting.popleft())
            self.finished.emit(cancel)

        try:
            if self.pieces:
                play_pieces(list(self.pieces))
                return
            while not cancel.is_set():
                if info is None:  # видео не выбрано: показываем только баннер
                    if not banner:
                        return
                    play_banner(None)
                    continue
                length = min(seconds, info.duration - begin)
                cut = max(round(length * moment * preview.FPS), 1)
                audio = track(info, begin, length)
                shown = 0
                for main in preview.frames(ffmpeg, info, begin, length, self.width, cancel):
                    show(main, None, next(audio, silence), self.volume)
                    shown += 1
                    if shown == cut:
                        play_banner(main)
                if not shown:
                    raise RuntimeError("В этом месте нет кадров, передвиньте ползунок времени.")
                for chunks in sounds:
                    getattr(chunks, "close", lambda: None)()
                sounds.clear()
                if not self.loop:
                    while waiting and not cancel.wait(1 / preview.FPS):
                        self.frame.emit(cancel, *waiting.popleft())
                    self.finished.emit(cancel)
                    break
                if restart_from:  # после паузы круг продолжается с начала отрезка
                    begin, seconds = restart_from
        except Cancelled:
            pass
        except Exception as error:
            log.warning("Предпросмотр: %s", error)
            self.failed.emit(cancel, str(error))
        finally:
            for chunks in sounds:
                getattr(chunks, "close", lambda: None)()
            if output is not None:
                output.close()


class Preview(QWidget):
    source_changed = Signal(object)  # новый стоп-кадр исходного видео (QImage)
    banner_loaded = Signal(object)   # прочитан файл баннера (Banner)

    def __init__(self, settings: SettingsManager):
        super().__init__()
        self.settings = settings
        self.preset = Preset()
        self.info: MediaInfo | None = None
        self.source: QImage | None = None
        self.banner_info: MediaInfo | None = None
        self.banner: Banner | None = None  # файл с ключом по цвету, как в готовом клипе
        self.banner_image: QImage | None = None
        self.keying = Keying()
        self.still_seconds = 3.0
        self.banner_corner = ""  # цвет фона баннера по углам кадра, если он однотонный
        self.placement = Placement(0.9, 0.4, 0.5, 0.5)
        self.moment = 0.5
        self.canvas: QImage | None = None
        self._smart_x = 0.5
        self._task = None
        self._again = False
        # Путь в том виде, в каком его передали: Path меняет косые черты.
        self._banner_path = ""
        self._loading: set = set()  # фоновые чтения файлов
        self._wanted_video = None
        self.range = None  # (начало, длительность) или весь файл
        self._playing_banner: QImage | None = None
        self._playing_frame: QImage | None = None

        self._run_plan = (0.0, 0, 0.0, 1)  # начало, кадров; начало и кадров следующих кругов
        self._shown = 0
        space_toggles(self, self.toggle)

        self.player = Player()
        self.player.frame.connect(self._on_frame)
        self.player.failed.connect(self._on_player_error)
        self.player.warning.connect(self._on_player_warning)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.choose_button = QPushButton("Видео для предпросмотра…")
        self.choose_button.clicked.connect(self.choose)
        layout.addWidget(self.choose_button)
        row = QHBoxLayout()
        self.play_button = QPushButton()
        show_playing(self.play_button, False)
        self.play_button.setToolTip("Пробел")
        self.play_button.clicked.connect(self.toggle)
        row.addWidget(self.play_button)
        self.time = SeekSlider(Qt.Orientation.Horizontal)
        self.time.setRange(0, 1000)
        self.time.setValue(300)
        self.time.valueChanged.connect(self._time_changed)
        self.time.sliderReleased.connect(self._restart)
        follow_clicks(self.time, self._restart)
        row.addWidget(self.time, 1)
        layout.addLayout(row)
        self.screen = Screen()
        layout.addWidget(self.screen)
        sound = self.sound_row = QHBoxLayout()
        self.volume_label = label("Громкость предпросмотра")
        sound.addWidget(self.volume_label)
        self.volume = SeekSlider(Qt.Orientation.Horizontal)
        self.volume.setRange(0, 100)
        self.volume.setValue(settings.current.preview_volume)
        self.volume.setToolTip("Влияет только на предпросмотр, не на готовые клипы")
        self.volume.valueChanged.connect(self._volume_changed)
        self.volume.sliderReleased.connect(self.save_volume)
        sound.addWidget(self.volume, 1)
        layout.addLayout(sound)
        self.player.volume = self.volume.value() / 100
        self.message = label("Показан образец кадра. Выберите видео, чтобы увидеть настоящий.", "muted")
        self.message.setFixedWidth(304)
        layout.addWidget(self.message)
        layout.addStretch()
        self.redraw()

    # --- что показывать

    @property
    def playing(self) -> bool:
        return self.player.cancel is not None

    @property
    def busy(self) -> bool:
        return self._task is not None or bool(self._loading)

    @property
    def position(self) -> float:
        if not self.info:
            return 0.0
        start, length = self.range or (0.0, self.info.duration)
        return min(start + length * self.time.value() / 1001, max(self.info.duration - 0.1, 0))

    def set_preset(self, preset: Preset) -> None:
        became_smart = preset.mode == "smart" and self.preset.mode != "smart"
        self.preset = preset
        if became_smart:
            self.request_frame()
        self.redraw()

    def set_banner(self, path: str, placement: Placement, moment: float,
                   keying: Keying = Keying(), still_seconds: float = 3.0) -> None:
        self.placement = placement
        moved = moment != self.moment
        self.moment = moment
        looks = (keying, still_seconds) != (self.keying, self.still_seconds)
        self.keying, self.still_seconds = keying, still_seconds
        if path != self._banner_path or (looks and path):
            if path != self._banner_path:  # старый файл больше не показываем
                self.banner_info = self.banner = self.banner_image = None
            self._banner_path = path
            self._load_banner(path)
            self._restart()
        elif moved:
            self._restart()
        self.redraw()

    def _in_background(self, job, done, failed) -> None:
        """Запуск FFmpeg занимает доли секунды и не должен останавливать окно."""
        task = workers.Task(job)
        self._loading.add(task)

        def finish(handler, value):
            self._loading.discard(task)
            handler(value)

        task.signals.done.connect(lambda value: finish(done, value))
        task.signals.failed.connect(lambda text: finish(failed, text))
        workers.start(task)

    def _load_banner(self, path: str) -> None:
        if not path:
            self.banner_info = self.banner = self.banner_image = None
            return
        directory = self.settings.current.ffmpeg_dir
        ffmpeg, ffprobe = find_tool("ffmpeg", directory), find_tool("ffprobe", directory)
        if not ffmpeg or not ffprobe:
            self._banner_path = ""
            self.message.setText("FFmpeg не найден. Укажите его папку в настройках.")
            return

        keying, still_seconds = self.keying, self.still_seconds

        def job():
            info = probe(ffprobe, Path(path))
            banner = Banner(info, keying=keying, still_seconds=still_seconds)
            moment = info.duration / 2
            plain = Banner(info, still_seconds=still_seconds)
            raw = preview.grab_frame(ffmpeg, info, moment, BANNER_WIDTH, plain)
            shown = (preview.grab_frame(ffmpeg, info, moment, BANNER_WIDTH, banner)
                     if banner.keyed else raw)
            return banner, shown, corner_color(*raw)

        def done(result):
            if path != self._banner_path or (keying, still_seconds) != (
                    self.keying, self.still_seconds):  # пока читали, настройки сменились
                return
            self.banner = result[0]
            self.banner_info = self.banner.info
            self.banner_image = image_from_rgb(*result[1])
            self.banner_corner = result[2]
            extra = (", прозрачный фон" if self.banner_info.alpha
                     else ", фон убирается" if self.banner.keyed else "")
            self.message.setText(
                f"Баннер: {self.banner_info.path.name}, {self.banner.duration:.1f} с{extra}"
            )
            self._restart()
            self.redraw()
            self.banner_loaded.emit(self.banner)

        def failed(text):
            if path == self._banner_path:
                self._banner_path = ""  # при следующем открытии попробуем снова
                self.message.setText(f"Баннер не открывается: {text}")

        self.message.setText("Открываю баннер…")
        self._in_background(job, done, failed)

    def overlays(self) -> list:
        """Картинки и надписи поверх кадра: есть только у редактора с дорожками."""
        return []

    def redraw(self) -> None:
        preset = self.preset
        if preset.mode == "smart":
            preset = replace(preset, mode="crop", x=self._smart_x)
        if self.playing and self._playing_frame is not False:
            source = self._playing_frame or self.source
            banner = self._playing_banner
        else:
            source, banner = self.source, self.banner_image
        if source is None:  # видео не выбрано: настройки видны на образце кадра
            source = placeholder()
        self.canvas = compose(source, preset, banner, self.placement, self.overlays())
        self.screen.show_image(self.canvas)

    # --- исходное видео

    def choose(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Видео для предпросмотра", "", VIDEO_FILTER)
        if path:
            self.load(Path(path))

    @property
    def has_video(self) -> bool:
        return self._wanted_video is not None

    def show_still(self, image: QImage | None, text: str) -> None:
        """Готовый кадр вместо видео; None возвращает образец."""
        self.stop()
        self._wanted_video = self.info = self.range = None
        self.source = image
        self.message.setText(text)
        self.source_changed.emit(image or placeholder())
        self.redraw()

    def load(self, path: Path, part: tuple[float, float] | None = None) -> None:
        ffprobe = find_tool("ffprobe", self.settings.current.ffmpeg_dir)
        if not ffprobe:
            self.message.setText("FFprobe не найден. Укажите папку FFmpeg в настройках.")
            return
        self.stop()
        self._wanted_video = path
        self.range = part
        if part:
            self.time.setValue(0)

        def done(info):
            if path == self._wanted_video:
                self.info = info
                self.message.setText(info.path.name)
                self.request_frame()

        self.message.setText("Открываю видео…")
        self._in_background(lambda: probe(ffprobe, path), done, self.message.setText)

    def _volume_changed(self, value: int) -> None:
        self.player.volume = value / 100  # действует сразу, без перезапуска

    def save_volume(self) -> None:
        if self.volume.value() != self.settings.current.preview_volume:
            try:
                self.settings.update(preview_volume=self.volume.value())
            except OSError:
                log.exception("Не удалось запомнить громкость предпросмотра")

    def _on_player_warning(self, run, text: str) -> None:
        if run is self.player.cancel:
            self.message.setText(f"Без звука: {text}")

    def set_range(self, part: tuple[float, float]) -> None:
        """Другой отрезок того же файла."""
        self.range = part
        self.request_frame()
        self._restart()

    def _time_changed(self, *_) -> None:
        if not self.playing:
            self.request_frame()

    def request_frame(self) -> None:
        """Пока читается один кадр, запоминается только последний запрос."""
        if not self.info:
            return
        if self._task:
            self._again = True
            return
        ffmpeg = find_tool("ffmpeg", self.settings.current.ffmpeg_dir)
        if not ffmpeg:
            self.message.setText("FFmpeg не найден. Укажите его папку в настройках.")
            return
        info, moment, preset = self.info, self.position, self.preset

        def job():
            data = preview.grab_frame(ffmpeg, info, moment, MAIN_WIDTH)
            position = 0.5
            if preset.mode == "smart":
                length = min(6.0, max(info.duration - moment, 1.0))
                position = smart.resolve(
                    preset, ffmpeg, info, moment, length, threading.Event()
                ).x
            return data, position

        self._task = workers.Task(job)
        self._task.signals.done.connect(self._frame_ready)
        self._task.signals.failed.connect(self._frame_failed)
        workers.start(self._task)

    def _frame_ready(self, result) -> None:
        data, self._smart_x = result
        self.source = image_from_rgb(*data)
        self.source_changed.emit(self.source)
        self.redraw()
        self._next()

    def _frame_failed(self, text: str) -> None:
        self.message.setText(text)
        self._next()

    def _next(self) -> None:
        self._task = None
        if self._again:
            self._again = False
            self.request_frame()

    # --- воспроизведение

    def toggle(self) -> None:
        if self.playing:
            self.stop()
        else:
            self.play()

    def play(self) -> None:
        ffmpeg = find_tool("ffmpeg", self.settings.current.ffmpeg_dir)
        if not ffmpeg or not (self.info or self.banner_info):
            self.message.setText("Сначала выберите видео для предпросмотра.")
            return
        self._playing_frame, self._playing_banner = None, None
        begin = min(self.position, max(self.info.duration - 1, 0)) if self.info else 0.0
        self.player.sample_seconds = SAMPLE_SECONDS
        self.player.restart_from = None
        if self.info and self.range:  # играем остаток клипа
            start, length = self.range
            begin = self.position
            if start + length - begin < 1:
                begin = start
            self.player.sample_seconds = start + length - begin
            self.player.restart_from = (start, length)
        if self.info:
            seconds = min(self.player.sample_seconds, self.info.duration - begin)
            again, whole = self.player.restart_from or (begin, seconds)
            whole = min(whole, self.info.duration - again)
            self._run_plan = (begin, max(round(seconds * preview.FPS), 1),
                              again, max(round(whole * preview.FPS), 1))
        self._shown = 0
        self.player.start(ffmpeg, self.info, begin, self.banner, self.moment)
        show_playing(self.play_button, True)

    def _restart(self) -> None:
        if self.playing:
            self.play()

    def stop(self) -> None:
        was_playing = self.playing
        self.player.stop()
        show_playing(self.play_button, False)
        if was_playing:
            if self._playing_frame:  # на паузе остаётся тот кадр, на котором остановились
                self.source = self._playing_frame
            self.redraw()

    def _on_frame(self, run, main, advert) -> None:
        if run is not self.player.cancel:  # кадр от уже остановленного запуска
            return
        if isinstance(main, QImage):  # кадр из памяти уже картинка
            self._playing_frame = main
        else:
            self._playing_frame = image_from_rgb(*main) if main else None
        self._playing_banner = image_from_rgb(*advert) if advert else None
        if main and not advert:  # во время баннера клип стоит
            self._move_slider()
        self.redraw()

    def _move_slider(self) -> None:
        """Ставит ползунок туда, где сейчас идёт воспроизведение."""
        if not self.info or self.time.isSliderDown():
            return
        begin, first, again, whole = self._run_plan
        number = self._shown
        self._shown += 1
        if number >= first:
            begin, number = again, (number - first) % whole
        start, length = self.range or (0.0, self.info.duration)
        part = (begin + number / preview.FPS - start) / max(length, 0.1)
        self.time.setValue(round(min(max(part, 0.0), 1.0) * 1001))

    def _on_player_error(self, run, text: str) -> None:
        if run is self.player.cancel:
            self.stop()
            self.message.setText(text)

    def hideEvent(self, event) -> None:
        self.stop()
        super().hideEvent(event)
