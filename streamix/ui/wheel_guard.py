"""Колесо мыши не меняет значения в списках и числовых полях, а прокручивает страницу."""

from PySide6.QtCore import QEvent, QObject
from PySide6.QtWidgets import (
    QAbstractScrollArea, QAbstractSpinBox, QApplication, QComboBox,
)


class WheelGuard(QObject):
    """Фильтр событий приложения. Открытый список по-прежнему прокручивается колесом."""

    def eventFilter(self, watched, event):
        if event.type() != QEvent.Type.Wheel or not isinstance(
            watched, (QComboBox, QAbstractSpinBox)
        ):
            return False
        # Прокрутку передаём явно ближайшей странице, которую есть куда прокручивать.
        parent = watched.parentWidget()
        while parent is not None:
            if isinstance(parent, QAbstractScrollArea):
                bar = parent.verticalScrollBar()
                if bar.maximum() > bar.minimum():
                    QApplication.sendEvent(bar, event.clone())
                    break
            parent = parent.parentWidget()
        event.accept()
        return True
