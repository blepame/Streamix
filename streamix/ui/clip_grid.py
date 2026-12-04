"""Клипы плиткой: крупное превью, метка интереса и вопрос «Правдива?»."""

import json

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView, QLabel, QListView, QListWidget, QListWidgetItem, QVBoxLayout, QWidget,
)

from streamix.core.constants import CATEGORY_LABELS
from streamix.core.database import Database
from streamix.core.environment import format_size
from streamix.detection.events import reasons_from_features
from streamix.ui.feedback import Rating

ID_ROLE = Qt.ItemDataRole.UserRole
# Путь хранится отдельно: подсказка — это текст для человека, в ней бывает и речь клипа.
PATH_ROLE = Qt.ItemDataRole.UserRole + 1

CARD_WIDTH = 164
THUMB = QSize(126, 224)
BATCH = 40  # столько карточек добавляется за раз: тысячи сразу подвешивают окно


def why(clip) -> str:
    """Из-за чего программа выбрала клип."""
    reasons = reasons_from_features(json.loads(clip["features"] or "{}"))
    return "Выбран за: " + ", ".join(reasons) if reasons else ""


def said(clip, limit: int = 90) -> str:
    """Начало расшифровки речи, если она есть."""
    text = clip["transcript"] or ""
    if not text:
        return ""
    return "Речь: " + (text if len(text) <= limit else text[:limit].rstrip() + "…")


class _Line(QLabel):
    """Одна строка; не поместившееся заменяется многоточием."""

    def __init__(self, text: str, name: str = "", cut=Qt.TextElideMode.ElideRight):
        super().__init__()
        self.full = text
        self.cut = cut
        self.setTextFormat(Qt.TextFormat.PlainText)
        if name:
            self.setObjectName(name)
        self.setMinimumWidth(1)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.setText(self.fontMetrics().elidedText(
            self.full, self.cut, self.width()
        ))


class ClipCard(QWidget):
    def __init__(self, database: Database, clip):
        super().__init__()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 10, 10, 8)
        layout.setSpacing(4)
        self.preview = QLabel()
        self.preview.setObjectName("thumb")
        self.preview.setFixedSize(THUMB)
        self.preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        picture = QPixmap(clip["thumbnail_path"] or "")
        if picture.isNull():
            self.preview.setText("Нет превью")
        else:
            self.preview.setPixmap(picture.scaled(
                THUMB, Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            ))
        layout.addWidget(self.preview, 0, Qt.AlignmentFlag.AlignHCenter)
        mark = f"{CATEGORY_LABELS[clip['category']]} · {clip['score']}"
        if clip["ai_score"] is not None:
            mark += f" · ИИ {clip['ai_score']}"
        self.badge = QLabel(mark)
        if clip["ai_score"] is not None:
            self.badge.setToolTip(
                f"Программа: {clip['base_score']}, ИИ: {clip['ai_score']}, итог — среднее."
            )
        self.badge.setObjectName("badge")
        self.badge.setProperty("level", clip["category"])
        layout.addWidget(self.badge, 0, Qt.AlignmentFlag.AlignLeft)
        # посередине: в конце названия номер клипа
        self.title = _Line(clip["title"], cut=Qt.TextElideMode.ElideMiddle)
        layout.addWidget(self.title)
        layout.addWidget(_Line(f"{clip['streamer']} · {clip['stream_date']}", "muted"))
        layout.addWidget(_Line(
            f"{clip['duration']:.0f} с · {format_size(clip['size_bytes'])}", "muted"
        ))
        layout.addWidget(_Line(why(clip), "muted"))
        layout.addWidget(_Line(said(clip), "muted"))
        self.rating = Rating(database, clip["id"])
        layout.addWidget(self.rating)


class ClipGrid(QListWidget):
    rated = Signal()

    def __init__(self, database: Database):
        super().__init__()
        self.database = database
        self.clips: list = []
        self.setObjectName("clips")
        self.setViewMode(QListView.ViewMode.IconMode)
        self.setResizeMode(QListView.ResizeMode.Adjust)
        self.setMovement(QListView.Movement.Static)
        self.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.setUniformItemSizes(True)
        self.setSpacing(6)
        self.setMinimumHeight(380)
        self.verticalScrollBar().setSingleStep(40)
        self.verticalScrollBar().valueChanged.connect(self._scrolled)

    def show_clips(self, clips: list) -> None:
        """Заменяет список, сохраняя выбранный клип и место прокрутки."""
        item = self.currentItem()
        selected = item.data(ID_ROLE) if item else None
        loaded, scrolled = self.count(), self.verticalScrollBar().value()
        self.clear()
        self.clips = list(clips)
        position = next((n for n, c in enumerate(self.clips) if c["id"] == selected), -1)
        self.load_more(max(loaded, position + 1, BATCH))
        if position >= 0:
            self.setCurrentRow(position)
        self.doItemsLayout()
        self.verticalScrollBar().setValue(scrolled)

    def load_more(self, count: int = BATCH) -> None:
        for clip in self.clips[self.count():self.count() + count]:
            card = ClipCard(self.database, clip)
            card.rating.saved.connect(self.rated)
            item = QListWidgetItem()
            item.setData(ID_ROLE, clip["id"])
            item.setData(PATH_ROLE, clip["file_path"])
            spoken = said(clip, 2000)
            item.setToolTip(clip["file_path"] + ("\n" + spoken if spoken else ""))
            card.ensurePolished()
            item.setSizeHint(QSize(CARD_WIDTH, card.sizeHint().height()))
            self.addItem(item)
            self.setItemWidget(item, card)

    def card(self, row: int) -> ClipCard:
        return self.itemWidget(self.item(row))

    def _scrolled(self, value: int) -> None:
        if value >= self.verticalScrollBar().maximum() - 600 and self.count() < len(self.clips):
            self.load_more()
