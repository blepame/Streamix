"""Карточки идущих эфиров на «Доске»."""

from dataclasses import dataclass

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QGridLayout, QHBoxLayout, QPushButton, QVBoxLayout, QWidget

from streamix.ui.pages.common import card, label

LAG_SECONDS = 40  # запись идёт кусками по 10 с, меньшее отставание — обычное дело
COLUMNS = 3
STATES = {
    "connecting": "Подключаюсь",
    "waiting": "Жду эфира",
    "live": "В эфире",
    "stopping": "Останавливаю",
    "done": "Завершён",
    "failed": "Ошибка",
}


@dataclass(frozen=True)
class StreamState:
    channel: str
    state: str  # ключ STATES
    recorded: float = 0.0
    analyzed: float = 0.0
    clips: int = 0
    message: str = ""

    @property
    def lag(self) -> float:
        """Насколько анализ отстал от записи, если это уже заметно."""
        behind = self.recorded - self.analyzed
        return behind if self.state == "live" and behind > LAG_SECONDS else 0.0


def _time(seconds: float) -> str:
    total = int(seconds)
    return f"{total // 3600}:{total % 3600 // 60:02}:{total % 60:02}"


class LiveCard(QWidget):
    stop_requested = Signal(str)

    def __init__(self, channel: str):
        super().__init__()
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        frame, layout = card()
        outer.addWidget(frame)
        top = QHBoxLayout()
        self.title = label(channel, "heading")
        top.addWidget(self.title, 1)
        self.badge = label("", "badge")
        self.badge.setWordWrap(False)
        top.addWidget(self.badge, 0, Qt.AlignmentFlag.AlignTop)
        layout.addLayout(top)
        numbers = QHBoxLayout()
        self.values = []
        for title in ("Записано", "Разобрано", "Клипов"):
            column = QVBoxLayout()
            column.addWidget(label(title, "muted"))
            value = label("—", "number")
            column.addWidget(value)
            numbers.addLayout(column)
            self.values.append(value)
        layout.addLayout(numbers)
        self.note = label("", "muted")
        layout.addWidget(self.note)
        layout.addStretch()  # у карточек в одном ряду строки должны стоять вровень
        self.stop_button = QPushButton("Стоп")
        self.stop_button.clicked.connect(lambda: self.stop_requested.emit(channel))
        layout.addWidget(self.stop_button)

    def show_state(self, stream: StreamState) -> None:
        self.badge.setText(STATES[stream.state])
        level = "warning" if stream.lag else {"live": "high", "failed": "failed"}.get(
            stream.state, "low")
        if self.badge.property("level") != level:
            self.badge.setProperty("level", level)
            self.badge.style().unpolish(self.badge)
            self.badge.style().polish(self.badge)
        for value, text in zip(self.values, (
            _time(stream.recorded), _time(stream.analyzed), str(stream.clips)
        )):
            value.setText(text)
        note = f"Анализ отстаёт на {stream.lag:.0f} с." if stream.lag else stream.message
        self.note.setText(note)
        self.note.setVisible(bool(note))
        self.stop_button.setVisible(stream.state in ("connecting", "waiting", "live"))


class LiveCards(QWidget):
    stop_requested = Signal(str)

    def __init__(self):
        super().__init__()
        self.cards: dict[str, LiveCard] = {}
        self._grid = QGridLayout(self)
        self._grid.setContentsMargins(0, 0, 0, 0)
        for column in range(COLUMNS):
            self._grid.setColumnStretch(column, 1)
        self.hide()

    def show_streams(self, streams: list) -> None:
        if [s.channel for s in streams] != list(self.cards):  # другая группа эфиров
            for old in self.cards.values():
                old.hide()
                old.deleteLater()
            self.cards = {}
            for number, stream in enumerate(streams):
                widget = LiveCard(stream.channel)
                widget.stop_requested.connect(self.stop_requested)
                self._grid.addWidget(widget, number // COLUMNS, number % COLUMNS)
                self.cards[stream.channel] = widget
        for stream in streams:
            self.cards[stream.channel].show_state(stream)
        self.setVisible(bool(streams))
