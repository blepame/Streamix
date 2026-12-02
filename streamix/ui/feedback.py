"""Вопрос «Правдива?» в списках клипов."""

import logging
import sqlite3

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QCheckBox, QDialog, QDialogButtonBox, QHBoxLayout, QPushButton, QVBoxLayout, QWidget,
)

from streamix.core.database import Database
from streamix.detection.calibration import REASONS
from streamix.ui.pages.common import label

log = logging.getLogger(__name__)


class ReasonsDialog(QDialog):
    def __init__(self, chosen: tuple[str, ...], parent: QWidget):
        super().__init__(parent)
        self.setWindowTitle("Что не понравилось?")
        layout = QVBoxLayout(self)
        layout.addWidget(label("Что не понравилось? Можно выбрать несколько или ничего."))
        self.boxes = {}
        for key, title in REASONS.items():
            box = QCheckBox(title)
            box.setChecked(key in chosen)
            self.boxes[key] = box
            layout.addWidget(box)
        buttons = QDialogButtonBox()
        buttons.addButton("Сохранить «Нет»", QDialogButtonBox.ButtonRole.AcceptRole)
        buttons.addButton("Отмена", QDialogButtonBox.ButtonRole.RejectRole)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def reasons(self) -> tuple[str, ...]:
        return tuple(key for key, box in self.boxes.items() if box.isChecked())


class Rating(QWidget):
    """Кнопки Да / Нет для одного клипа; ответ можно менять."""

    saved = Signal()

    def __init__(self, database: Database, clip_id: int):
        super().__init__()
        self.database = database
        self.clip_id = clip_id
        layout = QHBoxLayout(self)
        layout.setContentsMargins(4, 2, 4, 2)
        self.yes = QPushButton("Да")
        self.no = QPushButton("Нет")
        for button in (self.yes, self.no):
            button.setProperty("rating", "off")
            layout.addWidget(button)
        self.yes.clicked.connect(lambda: self._save(True, ()))
        self.no.clicked.connect(self._ask)
        self.reload()

    def reload(self) -> None:
        liked, reasons = self.database.feedback(self.clip_id)
        for button, value, state in ((self.yes, True, "yes"), (self.no, False, "no")):
            chosen = liked is value
            button.setText(("✓ " if chosen else "") + ("Да" if value else "Нет"))
            button.setProperty("rating", state if chosen else "off")
            # Стиль зависит от свойства: его нужно применить заново.
            button.style().unpolish(button)
            button.style().polish(button)
        self.no.setToolTip(", ".join(REASONS[r] for r in reasons if r in REASONS))

    def _ask(self) -> None:
        dialog = ReasonsDialog(self.database.feedback(self.clip_id)[1], self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self._save(False, dialog.reasons())

    def _save(self, liked: bool, reasons: tuple[str, ...]) -> None:
        try:
            self.database.set_feedback(self.clip_id, liked, reasons)
        except sqlite3.Error:
            log.exception("Не удалось сохранить ответ")
            self.setToolTip("Не удалось сохранить ответ, повторите.")
            return
        self.reload()
        self.saved.emit()
