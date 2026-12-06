"""Настройки кадра 9:16: общие для страницы Presets и редактора клипа."""

from dataclasses import replace
from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox, QColorDialog, QComboBox, QFileDialog, QFormLayout, QHBoxLayout, QLineEdit,
    QPushButton, QSlider, QVBoxLayout, QWidget,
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
    ("title_size", "Размер надписи", ("blur", "crop", "game_cam", "smart")),
    ("title_y", "Высота надписи", ("blur", "crop", "smart")),
)
# заголовок группы и её ползунки
GROUPS = (
    ("Положение", ("zoom", "x", "y", "cam_share")),
    ("Область исходного кадра", ("crop_left", "crop_top", "crop_width", "crop_height")),
    ("Заголовок", ("title_size", "title_y")),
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
        self._rows = {}     # строка формы: ползунок вместе с числом
        self._headers = []  # (подпись группы, её поля)
        titles = {name: title for name, title, _modes in SLIDERS}
        for group, names in GROUPS:
            header = label(group, "muted")
            form.addRow(header)
            self._headers.append((header, names))
            if "title_size" in names:
                self.title = QLineEdit()
                self.title.setMaxLength(100)
                self.title.setPlaceholderText("Пусто — без заголовка")
                self.title.setToolTip("С веб-камерой надпись стоит между камерой и игрой")
                self.title.textChanged.connect(self._edited)
                form.addRow("Текст", self.title)
                self.title_seconds = QSlider(Qt.Orientation.Horizontal)
                self.title_seconds.setToolTip("Сколько секунд с начала клипа виден заголовок")
                self.title_seconds_text = label("")
                self.title_seconds_text.setWordWrap(False)
                self.title_seconds_text.setAlignment(
                    Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                self.title_seconds_text.setMinimumWidth(
                    self.title_seconds_text.fontMetrics().horizontalAdvance("весь клип"))
                self.title_seconds.valueChanged.connect(self._show_seconds)
                self.title_seconds.valueChanged.connect(self._edited)
                self.clip_length = RANGES["title_seconds"][1]
                self._set_seconds_range(0.0)
                row = QWidget()
                inner = QHBoxLayout(row)
                inner.setContentsMargins(0, 0, 0, 0)
                inner.addWidget(self.title_seconds, 1)
                inner.addWidget(self.title_seconds_text)
                self._seconds_row = row
                form.addRow("Показывать", row)
            for name in names:
                slider = QSlider(Qt.Orientation.Horizontal)
                low, high = RANGES[name]
                slider.setRange(int(low * 100), int(high * 100))
                value = label("")
                value.setWordWrap(False)
                value.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                value.setMinimumWidth(value.fontMetrics().horizontalAdvance("0000 %"))
                value.setText(f"{slider.value()} %")
                slider.valueChanged.connect(lambda v, shown=value: shown.setText(f"{v} %"))
                slider.valueChanged.connect(self._edited)
                self.sliders[name] = slider
                row = QWidget()
                inner = QHBoxLayout(row)
                inner.setContentsMargins(0, 0, 0, 0)
                inner.addWidget(slider, 1)
                inner.addWidget(value)
                self._rows[name] = row
                form.addRow(titles[name], row)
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
        self.image_row = QWidget()
        image = QHBoxLayout(self.image_row)
        image.setContentsMargins(0, 0, 0, 0)
        self.image_button = QPushButton("Выбрать…")
        self.image_button.setToolTip("Картинка встанет на место веб-камеры, например аватар стримера")
        self.image_button.clicked.connect(self._pick_image)
        self.image_clear = QPushButton("Убрать")
        self.image_clear.clicked.connect(self._clear_image)
        self.image_name = label("", "muted")
        self.image_name.setWordWrap(False)
        for widget in (self.image_button, self.image_clear):
            image.addWidget(widget)
        image.addWidget(self.image_name, 1)
        form.addRow("Картинка вместо камеры", self.image_row)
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
        self._set_seconds_range(preset.title_seconds)
        self.title_seconds.setValue(round(preset.title_seconds * 2))
        if " ".join(self.title.text().split()) != preset.title:  # не сбивать курсор
            self.title.setText(preset.title)
        self._loading = False
        self._show_controls()

    def set_clip_length(self, seconds: float) -> None:
        """Ползунок длительности заголовка доходит до конца клипа (шаг 0,5 с)."""
        self.clip_length = max(float(seconds), 1.0)
        self._loading = True
        self._set_seconds_range(self.preset.title_seconds)
        self._loading = False

    def _set_seconds_range(self, chosen: float) -> None:
        # сохранённое значение длиннее клипа не теряется, пока его не тронул пользователь
        top = min(max(self.clip_length, chosen), RANGES["title_seconds"][1])
        self.title_seconds.setRange(0, round(top * 2))
        self._show_seconds(self.title_seconds.value())

    def _show_seconds(self, steps: int) -> None:
        self.title_seconds_text.setText(f"{steps / 2:.1f} с" if steps else "весь клип")

    def _show_controls(self) -> None:
        mode = self.preset.mode
        shown = {name for name, _title, modes in SLIDERS if mode in modes}
        for name, row in self._rows.items():
            self.form.setRowVisible(row, name in shown)
        for header, names in self._headers:
            self.form.setRowVisible(header, bool(shown.intersection(names)))
        blur_mode = mode == "blur"
        self.blur.setEnabled(blur_mode)
        color = self.preset.background
        self.background.setEnabled(blur_mode and color != "blur")
        self.background.setText("Цвет фона" if color == "blur" else f"Цвет фона {color}")
        camera = mode == "game_cam"
        picture = bool(self.preset.cam_image)
        self.cam_on_top.setVisible(camera)
        self.image_row.setVisible(camera)
        self.image_clear.setEnabled(picture)
        self.image_name.setText(Path(self.preset.cam_image).name if picture else "нет, камера из кадра")
        self.cam_hint.setVisible(camera and not picture)
        self.source.setVisible(camera and not picture)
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
            cam_on_top=self.cam_on_top.isChecked(), title=self.title.text(),
            title_seconds=self.title_seconds.value() / 2, **values,
        ))

    def _pick_image(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Картинка вместо камеры", self.preset.cam_image,
            "Картинки (*.png *.jpg *.jpeg *.webp *.bmp)",
        )
        if path:
            self._apply(replace(self.preset, cam_image=path))

    def _clear_image(self) -> None:
        self._apply(replace(self.preset, cam_image=""))

    def _pick_color(self) -> None:
        color = QColorDialog.getColor(parent=self)
        if color.isValid():
            self.preset = replace(self.preset, background=color.name())
            self._edited()

    def _camera_selected(self, left: float, top: float, width: float, height: float) -> None:
        self._apply(replace(
            self.preset, cam_left=left, cam_top=top, cam_width=width, cam_height=height
        ))
