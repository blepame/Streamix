"""Просмотр готового клипа внутри приложения."""

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog, QHBoxLayout, QPushButton, QSlider, QVBoxLayout

from streamix.clips import preview
from streamix.core.environment import find_tool
from streamix.core.settings import SettingsManager
from streamix.media.probe import probe
from streamix.ui.compose import image_from_rgb
from streamix.ui.pages.common import label
from streamix.ui.preview import Player, Screen, follow_clicks, space_toggles

VIEW_WIDTH = 540


class ClipViewer(QDialog):
    def __init__(self, settings: SettingsManager, path: Path, parent=None):
        """MediaError или OSError, если файл открыть нельзя."""
        super().__init__(parent)
        directory = settings.current.ffmpeg_dir
        self.ffmpeg = find_tool("ffmpeg", directory)
        ffprobe = find_tool("ffprobe", directory)
        if not self.ffmpeg or not ffprobe:
            raise OSError("FFmpeg не найден. Укажите его папку в настройках.")
        self.info = probe(ffprobe, path)
        self.settings = settings
        self.begin = 0.0
        self._frames = 0
        self.setWindowTitle(path.stem)

        self.player = Player()
        self.player.loop = False
        self.player.width = VIEW_WIDTH
        self.player.volume = settings.current.preview_volume / 100
        self.player.frame.connect(self._on_frame)
        self.player.finished.connect(self._on_finished)
        self.player.failed.connect(self._on_failed)
        self.player.warning.connect(lambda _run, text: self.message.setText(f"Без звука: {text}"))

        layout = QVBoxLayout(self)
        self.screen_view = Screen()
        layout.addWidget(self.screen_view, 0, Qt.AlignmentFlag.AlignHCenter)
        row = QHBoxLayout()
        self.button = QPushButton()
        self.button.clicked.connect(self.toggle)
        row.addWidget(self.button)
        self.position = QSlider(Qt.Orientation.Horizontal)
        self.position.setRange(0, int(self.info.duration * 10))
        self.position.sliderPressed.connect(self.stop)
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
        self.volume = QSlider(Qt.Orientation.Horizontal)
        self.volume.setRange(0, 100)
        self.volume.setValue(settings.current.preview_volume)
        self.volume.valueChanged.connect(lambda v: setattr(self.player, "volume", v / 100))
        sound.addWidget(self.volume, 1)
        layout.addLayout(sound)
        self.message = label("", "muted")
        layout.addWidget(self.message)
        self.finished.connect(self._closed)
        self.play()

    def play(self) -> None:
        if self.begin >= self.info.duration - 0.2:
            self.begin = 0.0
        self._frames = 0
        self._start = self.begin
        self.player.sample_seconds = self.info.duration - self.begin
        self.player.start(self.ffmpeg, self.info, self.begin, None, 0.5)
        self.button.setText("■ Пауза")

    def stop(self) -> None:
        self.player.stop()
        self.button.setText("▶ Играть")

    def toggle(self) -> None:
        if self.player.cancel is None:
            self.play()
        else:
            self.stop()

    def _show_time(self, seconds: float) -> None:
        self.begin = min(seconds, self.info.duration)
        if not self.position.isSliderDown():
            self.position.setValue(int(self.begin * 10))
        self.clock.setText(f"{self.begin:.0f} / {self.info.duration:.0f} с")

    def _on_frame(self, run, main, _advert) -> None:
        if run is not self.player.cancel or not main:
            return
        self.screen_view.show_image(image_from_rgb(*main))
        self._frames += 1
        self._show_time(self._start + self._frames / preview.FPS)

    def _seek(self) -> None:
        self.begin = self.position.value() / 10
        self.play()

    def _on_finished(self, run) -> None:
        if run is self.player.cancel:
            self.stop()
            self._show_time(self.info.duration)

    def _on_failed(self, run, text: str) -> None:
        if run is self.player.cancel:
            self.stop()
            self.message.setText(text)

    def _closed(self, _result: int) -> None:
        self.player.stop()
        if self.volume.value() != self.settings.current.preview_volume:
            try:
                self.settings.update(preview_volume=self.volume.value())
            except OSError:
                pass
