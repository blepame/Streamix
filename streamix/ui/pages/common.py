from PySide6.QtCore import QEvent, QObject, Qt
from shiboken6 import isValid
from PySide6.QtWidgets import QFrame, QLabel, QVBoxLayout, QWidget


def label(text: str, name: str = "") -> QLabel:
    widget = QLabel(text)
    widget.setWordWrap(True)
    widget.setTextFormat(Qt.TextFormat.PlainText)
    if name:
        widget.setObjectName(name)
    return widget


def card() -> tuple[QFrame, QVBoxLayout]:
    frame = QFrame()
    frame.setObjectName("card")
    layout = QVBoxLayout(frame)
    layout.setContentsMargins(16, 14, 16, 14)
    layout.setSpacing(8)
    return frame, layout


class EmptyHint(QObject):
    """Подсказка посреди списка или таблицы, пока в них ничего нет."""

    def __init__(self, view, text: str):
        super().__init__(view)
        self.view = view
        self.label = label(text, "empty")
        self.label.setParent(view.viewport())
        self.label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        model = view.model()
        for signal in (model.rowsInserted, model.rowsRemoved, model.modelReset):
            signal.connect(self.update)
        view.viewport().installEventFilter(self)
        self.update()

    def set_text(self, text: str) -> None:
        self.label.setText(text)

    def update(self, *_) -> None:
        if not isValid(self.view):  # окно закрывается, список уже удалён
            return
        self.label.setGeometry(self.view.viewport().rect().adjusted(24, 0, -24, 0))
        self.label.setVisible(self.view.model().rowCount() == 0)

    def eventFilter(self, watched, event):
        if event.type() == QEvent.Type.Resize:
            self.update()
        return False


class Page(QWidget):
    def __init__(self, title: str):
        super().__init__()
        self.body = QVBoxLayout(self)
        self.body.setContentsMargins(24, 20, 24, 20)
        self.body.setSpacing(14)
        self.body.addWidget(label(title, "title"))

    def refresh(self) -> None:
        """Вызывается при переходе на страницу."""
