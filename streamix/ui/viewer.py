"""Просмотр готового клипа внутри приложения."""

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QDialog, QHBoxLayout, QPushButton, QVBoxLayout

from streamix.clips import preview
from streamix.ui import workers
from streamix.core.environment import find_tool
from streamix.core.settings import SettingsManager
from streamix.media.probe import MediaError, probe
from streamix.ui.compose import image_from_rgb
from streamix.ui.pages.common import label
from streamix.ui.preview import (
    Player, Screen, SeekSlider, follow_clicks, show_playing, space_toggles,
)

VIEW_WIDTH = 540
PLAIN_HINT = (960, 720)   # исходник без пресета: стартовый размер экрана, дальше окно растягивается
PLAIN_DECODE = 1280       # ширина декодирования: крупнее окна, чтобы картинка оставалась резкой


class ClipViewer(QDialog):
    def __init__(self, settings: SettingsManager, path: Path, parent=None, still: str | None = None,
                 window: tuple[float, float] | None = None, title: str = "",
                 plain: bool = False):
        """MediaError или OSError, если файла или FFmpeg нет.

        window — (начало, длительность): показывается только этот отрезок файла, например
        клип внутри исходного фрагмента. plain — исходник без пресета: кадр не 9:16, окно
        сразу под него, без картинки-заглушки.

        Окно открывается сразу с картинкой still, а сведения о видео читаются в фоне:
        запуск ffprobe занимает заметное время.
        """
        super().__init__(parent)
        directory = settings.current.ffmpeg_dir
        self.ffmpeg = find_tool("ffmpeg", directory)
        ffprobe = find_tool("ffprobe", directory)
        if not self.ffmpeg or not ffprobe:
            raise OSError("FFmpeg не найден. Укажите его папку в настройках.")
        if not Path(path).is_file():
            raise MediaError(f"Файл клипа не найден: {path}")
        self.info = None  # появится, когда ffprobe прочитает файл
        self._gone = False
        self.settings = settings
        self.begin = 0.0   # отсчёт от начала показываемого отрезка
        self._frames = 0
        self.window = window
        self.plain = plain or bool(window)
        self.view_width = PLAIN_DECODE if self.plain else VIEW_WIDTH
        self.offset = window[0] if window else 0.0
        self.total = 0.0
        self.setWindowTitle(title or path.stem)

        self.player = Player()
        self.player.loop = False
        self.player.width = self.view_width
        self.player.volume = settings.current.preview_volume / 100
        self.player.frame.connect(self._on_frame)
        self.player.finished.connect(self._on_finished)
        self.player.failed.connect(self._on_failed)
        self.player.warning.connect(lambda _run, text: self.message.setText(f"Без звука: {text}"))

        layout = QVBoxLayout(self)
        self.screen_view = Screen()
        if self.plain:  # без пресета кадр не 9:16: окно сразу нужного размера, картинки пока нет
            self.screen_view.set_flexible(16 / 9, *PLAIN_HINT)
        elif still and not (picture := QImage(still)).isNull():
            self.screen_view.show_image(picture)
        if self.plain:
            layout.addWidget(self.screen_view, 1)
        else:
            layout.addWidget(self.screen_view, 0, Qt.AlignmentFlag.AlignHCenter)
        row = QHBoxLayout()
        self.button = QPushButton()
        self.button.clicked.connect(self.toggle)
        row.addWidget(self.button)
        self.position = SeekSlider(Qt.Orientation.Horizontal)
        self._resume = False  # играло ли видео, когда взялись за ползунок
        self.position.sliderPressed.connect(self._grab)
        self.position.sliderReleased.connect(self._seek)
        follow_clicks(self.position, self._seek)
        self.button.setToolTip("Пробел")
        space_toggles(self, self.toggle)
        row.addWidget(self.position, 1)
        self.clock = label("")
        self.clock.setWordWrap(False)
        row.addWidget(self.clock)
        layout.addLayout(row)
        sound = QHBoxLayout()
        sound.addWidget(label("Громкость"))
        self.volume = SeekSlider(Qt.Orientation.Horizontal)
        self.volume.setRange(0, 100)
        self.volume.setValue(settings.current.preview_volume)
        self.volume.valueChanged.connect(lambda v: setattr(self.player, "volume", v / 100))
        sound.addWidget(self.volume, 1)
        layout.addLayout(sound)
        self.message = label("Открываю видео…", "muted")
        layout.addWidget(self.message)
        self.finished.connect(self._closed)

        show_playing(self.button, False)
        self.button.setEnabled(False)
        self.position.setEnabled(False)
        self._probe = workers.Task(probe, ffprobe, path)
        self._probe.signals.done.connect(self._on_info)
        self._probe.signals.failed.connect(self._on_unreadable)
        workers.start(self._probe)

    def _on_info(self, info) -> None:
        if self._gone:  # окно закрыли раньше, чем прочитался файл: звук не включаем
            return
        self.info = info
        self.total = info.duration
        if self.window:
            self.total = min(self.window[1], max(info.duration - self.offset, 0.5))
        if self.plain:
            aspect = info.width / info.height
            if abs(aspect - self.screen_view.aspect) > 0.01:  # не 16:9: окно подгоняется под кадр
                self.screen_view.set_flexible(aspect, *PLAIN_HINT)
                self.adjustSize()
            self.view_width = min(PLAIN_DECODE, round(PLAIN_HINT[1] * 1.5 * aspect))
            self.player.width = self.view_width
        self.position.setRange(0, int(self.total * 10))
        self.position.setEnabled(True)
        self.button.setEnabled(True)
        self.message.setText("")
        self.play()

    def _on_unreadable(self, text: str) -> None:
        self.message.setText(text)

    def play(self) -> None:
        if self.info is None:
            return
        if self.begin >= self.total - 0.2:
            self.begin = 0.0
        self._frames = 0
        self._start = self.begin
        self.player.sample_seconds = self.total - self.begin
        self.player.start(self.ffmpeg, self.info, self.offset + self.begin, None, 0.5)
        show_playing(self.button, True)

    def stop(self) -> None:
        self.player.stop()
        show_playing(self.button, False)

    def toggle(self) -> None:
        if self.info is None:
            return
        if self.player.cancel is None:
            self.play()
        else:
            self.stop()

    def _show_time(self, seconds: float) -> None:
        self.begin = min(seconds, self.total)
        if not self.position.isSliderDown():
            self.position.setValue(int(self.begin * 10))
        self.clock.setText(f"{self.begin:.0f} / {self.total:.0f} с")

    def _on_frame(self, run, main, _advert) -> None:
        if run is not self.player.cancel or not main:
            return
        self.screen_view.show_image(image_from_rgb(*main))
        self._frames += 1
        self._show_time(self._start + self._frames / preview.FPS)

    def _grab(self) -> None:
        self._resume = self.player.cancel is not None
        self.stop()

    def _seek(self) -> None:
        """Играющее видео продолжает с нового места, на паузе показывается кадр оттуда."""
        playing = self._resume or self.player.cancel is not None
        self._resume = False
        self.begin = self.position.value() / 10
        if playing:
            self.play()
            return
        try:
            moment = min(self.offset + self.begin, max(self.info.duration - 0.1, 0))
            data = preview.grab_frame(self.ffmpeg, self.info, moment, self.view_width)
        except MediaError as error:
            self.message.setText(str(error))
            return
        self.screen_view.show_image(image_from_rgb(*data))
        self._show_time(self.begin)

    def _on_finished(self, run) -> None:
        if run is self.player.cancel:
            self.stop()
            self._show_time(self.total)

    def _on_failed(self, run, text: str) -> None:
        if run is self.player.cancel:
            self.stop()
            self.message.setText(text)

    def _closed(self, _result: int) -> None:
        self._gone = True
        self.player.stop()
        if self.volume.value() != self.settings.current.preview_volume:
            try:
                self.settings.update(preview_volume=self.volume.value())
            except OSError:
                pass
