"""Настройки кадра 9:16: общие для страницы Presets и редактора клипа."""

from dataclasses import replace

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox, QColorDialog, QComboBox, QFormLayout, QHBoxLayout, QPushButton, QSlider,
    QVBoxLayout, QWidget,
)

from streamix.clips.presets import MODES, RANGES, Preset
from streamix.ui.pages.common import label
from streamix.ui.preview import RegionLabel

# поле, подпись, режимы, в которых оно что-то меняет
SLIDERS = (
    ("zoom", "Масштаб", ("blur", "crop", "game_cam", "smart")),
    ("x", "Положение по горизонтали", ("blur", "crop", "game_cam")),
    ("y", "Положение по вертикали", ("blur", "crop", "game_cam", "smart")),
    ("crop_left", "Область: левый край", ("blur", "crop", "game_cam", "smart")),
    ("crop_top", "Область: верх", ("blur", "crop", "game_cam", "smart")),
    ("crop_width", "Область: ширина", ("blur", "crop", "game_cam", "smart")),
    ("crop_height", "Область: высота", ("blur", "crop", "game_cam", "smart")),
    ("cam_share", "Высота камеры в клипе", ("game_cam",)),
)


class FrameControls(QWidget):
    changed = Signal(object)  # Preset после изменения пользователем

    def __init__(self):
        super().__init__()
        self.preset = Preset()
        self._loading = False
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        form = QFormLayout()
        layout.addLayout(form)
        self.form = form
        self.mode = QComboBox()
        for key, title in MODES.items():
            self.mode.addItem(title, key)
        self.mode.currentIndexChanged.connect(self._edited)
        form.addRow("Вид", self.mode)
        self.sliders = {}
        for name, title, _modes in SLIDERS:
            slider = QSlider(Qt.Orientation.Horizontal)
            low, high = RANGES[name]
            slider.setRange(int(low * 100), int(high * 100))
            slider.valueChanged.connect(self._edited)
            self.sliders[name] = slider
            form.addRow(title, slider)
        self.background = QPushButton()
        self.background.clicked.connect(self._pick_color)
        self.blur = QCheckBox("Размытый фон")
        self.blur.toggled.connect(self._edited)
        row = QHBoxLayout()
        row.addWidget(self.blur)
        row.addWidget(self.background)
        form.addRow("Фон", row)
        self.cam_on_top = QCheckBox("Камера сверху")
        self.cam_on_top.toggled.connect(self._edited)
        form.addRow("", self.cam_on_top)
        self.cam_hint = label("Выделите мышью веб-камеру на кадре ниже (рамка — текущая область):", "muted")
        layout.addWidget(self.cam_hint)
        self.source = RegionLabel()
        self.source.selected.connect(self._camera_selected)
        layout.addWidget(self.source)
        self.set_preset(self.preset)

    def set_preset(self, preset: Preset) -> None:
        """Показывает значения пресета, не сообщая об изменении."""
        self._loading = True
        self.preset = preset
        self.mode.setCurrentIndex(self.mode.findData(preset.mode))
        for name, slider in self.sliders.items():
            slider.setValue(round(getattr(preset, name) * 100))
        self.blur.setChecked(preset.background == "blur")
        self.cam_on_top.setChecked(preset.cam_on_top)
        self._loading = False
        self._show_controls()

    def _show_controls(self) -> None:
        mode = self.preset.mode
        for name, _title, modes in SLIDERS:
            self.form.setRowVisible(self.sliders[name], mode in modes)
        blur_mode = mode == "blur"
        self.blur.setEnabled(blur_mode)
        color = self.preset.background
        self.background.setEnabled(blur_mode and color != "blur")
        self.background.setText("Цвет фона" if color == "blur" else f"Цвет фона {color}")
        camera = mode == "game_cam"
        self.cam_on_top.setVisible(camera)
        self.cam_hint.setVisible(camera)
        self.source.setVisible(camera)
        self.source.set_region(self.preset.cam_left, self.preset.cam_top,
                               self.preset.cam_width, self.preset.cam_height)

    def _apply(self, preset: Preset) -> None:
        self.preset = preset.normalized()
        self._show_controls()
        self.changed.emit(self.preset)

    def _edited(self, *_) -> None:
        if self._loading:
            return
        values = {name: slider.value() / 100 for name, slider in self.sliders.items()}
        background = self.preset.background
        if self.blur.isChecked():
            background = "blur"
        elif background == "blur":
            background = "#101010"
        self._apply(replace(
            self.preset, mode=self.mode.currentData(), background=background,
            cam_on_top=self.cam_on_top.isChecked(), **values,
        ))

    def _pick_color(self) -> None:
        color = QColorDialog.getColor(parent=self)
        if color.isValid():
            self.preset = replace(self.preset, background=color.name())
            self._edited()

    def _camera_selected(self, left: float, top: float, width: float, height: float) -> None:
        self._apply(replace(
            self.preset, cam_left=left, cam_top=top, cam_width=width, cam_height=height
        ))
