"""Поля для ссылок на эфиры: одно, кнопкой «+ Добавить стрим» — до MAX_STREAMS."""

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QCheckBox, QHBoxLayout, QLineEdit, QPushButton, QVBoxLayout, QWidget

from streamix.core.twitch_url import MAX_STREAMS
from streamix.ui.pages.common import label


class StreamRow(QWidget):
    """Ссылка, кнопка справа («Убрать» или «Стоп») и строка состояния под ними."""

    def __init__(self):
        super().__init__()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        top = QHBoxLayout()
        self.edit = QLineEdit()
        self.edit.setPlaceholderText("https://www.twitch.tv/канал")
        top.addWidget(self.edit, 1)
        self.remove_button = QPushButton("Убрать")
        top.addWidget(self.remove_button)
        self.stop_button = QPushButton("Стоп")
        self.stop_button.hide()
        top.addWidget(self.stop_button)
        layout.addLayout(top)
        self.status = label("", "muted")
        self.status.hide()
        layout.addWidget(self.status)

    def set_status(self, text: str) -> None:
        self.status.setText(text)
        self.status.setVisible(bool(text))


class StreamList(QWidget):
    changed = Signal()
    submitted = Signal()           # Enter в любом поле
    stop_requested = Signal(object)  # строка StreamRow

    def __init__(self):
        super().__init__()
        self.rows: list[StreamRow] = []
        self._locked = False
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self._rows_layout = QVBoxLayout()
        layout.addLayout(self._rows_layout)
        row = QHBoxLayout()
        self.add_button = QPushButton("+ Добавить стрим")
        self.add_button.clicked.connect(lambda: self.add_row().edit.setFocus())
        row.addWidget(self.add_button)
        row.addStretch()
        self.wait_box = QCheckBox("Ждать начала эфира")
        self.wait_box.setToolTip(
            "Если стример ещё не в эфире, анализ начнётся сам. После конца эфира программа\n"
            "ждёт следующий, пока не нажмёте «Стоп». Компьютер не должен уходить в сон."
        )
        row.addWidget(self.wait_box)
        layout.addLayout(row)
        self.add_row()

    def add_row(self, text: str = "") -> StreamRow | None:
        if len(self.rows) >= MAX_STREAMS:
            return None
        row = StreamRow()
        row.edit.setText(text)
        row.edit.textChanged.connect(lambda _: self.changed.emit())
        row.edit.returnPressed.connect(self.submitted)
        row.remove_button.clicked.connect(lambda: self.remove_row(row))
        row.stop_button.clicked.connect(lambda: self.stop_requested.emit(row))
        self.rows.append(row)
        self._rows_layout.addWidget(row)
        self._update()
        self.changed.emit()
        return row

    def remove_row(self, row: StreamRow) -> None:
        if self._locked or len(self.rows) == 1:
            return
        self._drop(row)

    def _drop(self, row: StreamRow) -> None:
        self.rows.remove(row)
        row.hide()
        row.deleteLater()
        self._update()
        self.changed.emit()

    def urls(self) -> list[str]:
        return [row.edit.text() for row in self.rows]

    def set_urls(self, urls: list[str]) -> None:
        self.mirror(urls)
        for row in self.rows:
            row.set_status("")

    def mirror(self, urls: list[str]) -> None:
        """Повторяет поля другого списка. Состояние под неизменившейся ссылкой остаётся."""
        urls = list(urls)[:MAX_STREAMS] or [""]
        while len(self.rows) > len(urls):
            self._drop(self.rows[-1])
        while len(self.rows) < len(urls):
            self.add_row()
        for row, url in zip(self.rows, urls):
            if row.edit.text() != url:
                row.edit.setText(url)
                row.set_status("")

    def set_locked(self, locked: bool) -> None:
        """Во время анализа набор каналов не меняется."""
        self._locked = locked
        self._update()

    def _update(self) -> None:
        for row in self.rows:
            row.edit.setEnabled(not self._locked)
            row.remove_button.setVisible(not self._locked and len(self.rows) > 1)
        self.add_button.setEnabled(not self._locked and len(self.rows) < MAX_STREAMS)
        self.wait_box.setEnabled(not self._locked)
