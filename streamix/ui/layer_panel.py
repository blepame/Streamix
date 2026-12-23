"""Свойства выбранного слоя: громкость и затухания звука, размер картинки, текст надписи."""

from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QFormLayout, QHBoxLayout, QLineEdit, QWidget

from streamix.clips.layers import Layer
from streamix.ui.pages.common import label
from streamix.ui.preview import SeekSlider

TITLES = {"sound": "Звук", "image": "Картинка", "text": "Текст"}
# поле слоя -> (подпись, виды слоёв, наименьшее, наибольшее, множитель ползунка, единица)
SLIDERS = {
    "volume": ("Громкость", ("sound",), 0, 200, 100, "%"),
    "fade_in": ("Нарастание", ("sound",), 0, 100, 10, "с"),
    "fade_out": ("Затухание", ("sound",), 0, 100, 10, "с"),
    "size": ("Размер", ("image", "text"), 5, 200, 100, "%"),
}


class LayerPanel(QWidget):
    changed = Signal(str, object)  # поле слоя и новое значение

    def __init__(self):
        super().__init__()
        self.form = QFormLayout(self)
        self.form.setContentsMargins(0, 0, 0, 0)
        self.heading = label("", "heading")
        self.form.addRow(self.heading)
        self.text = QLineEdit()
        self.text.setPlaceholderText("Надпись")
        self.text.textEdited.connect(lambda value: self.changed.emit("text", value))
        self.form.addRow("Текст", self.text)
        self.sliders: dict[str, tuple] = {}
        for name, (title, _kinds, low, high, scale, unit) in SLIDERS.items():
            row = QWidget()
            box = QHBoxLayout(row)
            box.setContentsMargins(0, 0, 0, 0)
            slider = SeekSlider(Qt.Orientation.Horizontal)  # щелчок сразу ставит значение
            slider.setRange(low, high)
            value = label("", "muted")
            value.setWordWrap(False)
            value.setFixedWidth(52)
            box.addWidget(slider, 1)
            box.addWidget(value)
            slider.valueChanged.connect(lambda raw, name=name: self._moved(name, raw))
            self.form.addRow(title, row)
            self.sliders[name] = (row, slider, value, scale, unit)
        self.hide()

    def show_layer(self, layer: Layer | None, heading: str = "") -> None:
        self.setVisible(layer is not None)
        if layer is None:
            return
        name = f": {Path(layer.path).name}" if layer.path else ""
        self.heading.setText(heading or TITLES[layer.kind] + name)
        self.form.setRowVisible(self.text, layer.kind == "text")
        # пробел в конце, пока печатают, не повод переписывать поле
        if layer.kind == "text" and self.text.text().split() != layer.text.split():
            self.text.setText(layer.text)
        for field, (row, slider, value, scale, unit) in self.sliders.items():
            self.form.setRowVisible(row, layer.kind in SLIDERS[field][1])
            current = getattr(layer, field)
            slider.blockSignals(True)
            slider.setValue(round(current * scale))
            slider.blockSignals(False)
            value.setText(self._format(current, unit))

    @staticmethod
    def _format(current: float, unit: str) -> str:
        return f"{current * 100:.0f} %" if unit == "%" else f"{current:.1f} {unit}"

    def _moved(self, name: str, raw: int) -> None:
        _row, _slider, value, scale, unit = self.sliders[name]
        value.setText(self._format(raw / scale, unit))
        self.changed.emit(name, raw / scale)
