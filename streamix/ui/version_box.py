"""Низ боковой панели: установленная версия, есть ли новее, и кнопка «Обновить»."""

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QPushButton, QVBoxLayout, QWidget

from streamix import __version__
from streamix.ui.pages.common import label

TEXTS = {
    "unknown": "Обновления ещё не проверялись",
    "off": "Проверка обновлений выключена",
    "checking": "Проверяю обновления…",
    "latest": "Вы на актуальной версии!",
    "available": "Вышла новая версия {version}",
    "failed": "Не удалось проверить обновления",
}


class VersionBox(QWidget):
    update_requested = Signal()

    def __init__(self, can_install: bool):
        super().__init__()
        self.can_install = can_install  # запуск из исходников установщиком не обновляется
        self.setObjectName("versionBox")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 10, 14, 14)
        layout.setSpacing(6)
        self.version = label(f"Ваша версия: v{__version__}", "versionText")
        layout.addWidget(self.version)
        self.state = label("", "versionState")
        layout.addWidget(self.state)
        self.button = QPushButton("Обновить")
        self.button.setObjectName("update")
        self.button.clicked.connect(self.update_requested)
        layout.addWidget(self.button)
        self.show_state("unknown")

    def show_state(self, kind: str, version: str = "") -> None:
        self.state.setText(TEXTS[kind].format(version=f"v{version}"))
        self.button.setVisible(kind == "available" and self.can_install)
