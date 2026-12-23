"""Клипы плиткой: крупное превью, метка интереса и вопрос «Правдива?»."""

import html
import json

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView, QHBoxLayout, QLabel, QListView, QListWidget, QListWidgetItem, QVBoxLayout,
    QWidget,
)

from streamix.core.constants import CATEGORY_LABELS
from streamix.core.database import Database
from streamix.core.environment import format_size
from streamix.detection.events import reasons_from_features
from streamix.ui.feedback import Rating

ID_ROLE = Qt.ItemDataRole.UserRole
# Путь хранится отдельно: подсказка — это текст для человека, в ней бывает и речь клипа.
PATH_ROLE = Qt.ItemDataRole.UserRole + 1
SIGNATURE_ROLE = Qt.ItemDataRole.UserRole + 2
# Всё, что видно на карточке: пока это не менялось, карточка не пересоздаётся.
SHOWN = ("title", "file_path", "thumbnail_path", "streamer", "stream_date", "duration",
         "size_bytes", "score", "category", "ai_score", "base_score", "liked", "reasons",
         "features", "transcript")

CARD_WIDTH = 164
THUMB = QSize(126, 224)
BATCH = 24  # столько карточек добавляется за раз: тысячи сразу подвешивают окно


def _signature(clip) -> str:
    return repr([clip[name] for name in SHOWN])


def reasons(clip) -> list[str]:
    """Из-за чего программа выбрала клип."""
    return reasons_from_features(json.loads(clip["features"] or "{}"))


def _tag(text: str) -> QLabel:
    widget = QLabel(text)
    widget.setObjectName("tag")
    widget.setTextFormat(Qt.TextFormat.PlainText)
    widget.ensurePolished()  # размер зависит от стиля
    return widget


class Tags(QWidget):
    """Причины выбора метками, не больше двух строк: высота у всех карточек одна."""

    ROWS, GAP, WIDTH = 2, 3, CARD_WIDTH - 20

    def __init__(self, names: list[str]):
        super().__init__()
        column = QVBoxLayout(self)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(self.GAP)
        self.names = names
        rows: list[list[QLabel]] = [[]]
        used = hidden = 0
        for name in names:
            tag = _tag(name)
            width = min(tag.sizeHint().width(), self.WIDTH)
            if rows[-1] and used + self.GAP + width > self.WIDTH:
                if len(rows) == self.ROWS:
                    hidden += 1
                    continue
                rows.append([])
                used = 0
            used += width + (self.GAP if rows[-1] else 0)
            rows[-1].append(tag)
        if hidden:  # место под «+N» освобождается за счёт последней метки
            more = _tag(f"+{hidden}")
            while len(rows[-1]) > 1 and sum(
                t.sizeHint().width() + self.GAP for t in rows[-1]
            ) + more.sizeHint().width() > self.WIDTH:
                rows[-1].pop()
                hidden += 1
                more.setText(f"+{hidden}")
            rows[-1].append(more)
        for tags in rows:
            line = QHBoxLayout()
            line.setSpacing(self.GAP)
            for tag in tags:
                line.addWidget(tag)
            line.addStretch()
            column.addLayout(line)
        column.addStretch()
        self.setFixedHeight(self.ROWS * _tag("Ру").sizeHint().height() + self.GAP)
        if names:
            self.setToolTip("Выбран за: " + ", ".join(names))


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
        self._fitted = -1  # ширина, под которую текст уже обрезан
        self.setTextFormat(Qt.TextFormat.PlainText)
        if name:
            self.setObjectName(name)
        self.setMinimumWidth(1)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        # Список пересчитывает размеры при каждом добавлении: повторять работу незачем.
        if self.width() == self._fitted:
            return
        self._fitted = self.width()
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
        if clip["ai_score"] is not None:  # на карточке мало места: уровень показывает цвет
            mark = f"{clip['score']} · ИИ {clip['ai_score']}"
        self.badge = QLabel(mark)
        if clip["ai_score"] is not None:
            self.badge.setToolTip(
                f"{CATEGORY_LABELS[clip['category']]} интерес. Программа: {clip['base_score']}, "
                f"ИИ: {clip['ai_score']}, итог {clip['score']} — среднее."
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
        layout.addWidget(Tags(reasons(clip)))
        speech = _Line(said(clip), "muted")
        if clip["transcript"]:  # <qt> переносит длинный текст по строкам
            speech.setToolTip(f"<qt>{html.escape(said(clip, 2000))}</qt>")
        layout.addWidget(speech)
        self.rating = Rating(database, clip["id"])
        layout.addWidget(self.rating)


class ClipGrid(QListWidget):
    rated = Signal()

    def __init__(self, database: Database):
        super().__init__()
        self.database = database
        self.clips: list = []
        self._busy = False  # идёт добавление карточек: прокрутка в это время ничего не подгружает
        self.setObjectName("clips")
        self.setViewMode(QListView.ViewMode.IconMode)
        self.setResizeMode(QListView.ResizeMode.Adjust)
        self.setMovement(QListView.Movement.Static)
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.setUniformItemSizes(True)
        self.setSpacing(6)
        self.setMinimumHeight(380)
        self.verticalScrollBar().setSingleStep(40)
        self.verticalScrollBar().valueChanged.connect(self._scrolled)

    def show_clips(self, clips: list) -> None:
        """Обновляет список, сохраняя выбранный клип и место прокрутки.

        Карточки, которые не изменились, остаются: новый клип стоит одной новой карточки,
        а не пересборки всего списка.
        """
        item = self.currentItem()
        selected = item.data(ID_ROLE) if item else None
        marked = set(self.selected_ids())
        loaded, scrolled = self.count(), self.verticalScrollBar().value()
        self.clips = list(clips)
        order = {clip["id"]: number for number, clip in enumerate(self.clips)}
        anchor = self._anchor()
        rebuilt = False
        self._busy = True
        self.setUpdatesEnabled(False)
        try:
            for row in reversed(range(self.count())):
                if self.item(row).data(ID_ROLE) not in order:
                    self._remove(row)
            places = [order[self.item(row).data(ID_ROLE)] for row in range(self.count())]
            if places != sorted(places):  # сменили сортировку: проще собрать заново
                self.clear()
                rebuilt = True
            position = order.get(selected, -1)
            # новые клипы сверху не должны выгрузить то, на что сейчас смотрят
            seen = order.get(anchor[0], -1) + BATCH // 2 if anchor and not rebuilt else 0
            last = max((order[i] for i in marked if i in order), default=-1)
            wanted = min(max(loaded, position + 1, last + 1, seen, BATCH), len(self.clips))
            for row, clip in enumerate(self.clips[:wanted]):
                current = self.item(row)
                if current is None or current.data(ID_ROLE) != clip["id"]:
                    self._insert(row, clip)
                elif current.data(SIGNATURE_ROLE) != _signature(clip):
                    self._fill_item(current, clip)
            while self.count() > wanted:
                self._remove(self.count() - 1)
            if position >= 0:
                self.setCurrentRow(position)
            if rebuilt or len(marked) > 1:  # выделение нескольких переживает обновление
                for row in range(self.count()):
                    self.item(row).setSelected(self.item(row).data(ID_ROLE) in marked)
            self.setUpdatesEnabled(True)
            self.doItemsLayout()
            bar = self.verticalScrollBar()
            bar.setValue(scrolled)
            # Новые клипы встают выше: прокрутка следует за клипом, а не за числом пикселей.
            if anchor and not rebuilt and anchor[0] in order:
                item = self.item(order[anchor[0]])
                bar.setValue(bar.value() + self.visualItemRect(item).top() - anchor[1])
        finally:
            self.setUpdatesEnabled(True)
            self._busy = False

    def selected_ids(self) -> list[int]:
        """Выделенные клипы в порядке списка."""
        return [self.item(row).data(ID_ROLE) for row in range(self.count())
                if self.item(row).isSelected()]

    def selectAll(self) -> None:
        """Ctrl+A выбирает весь список, а не только уже показанные карточки."""
        self.load_more(len(self.clips) - self.count())
        super().selectAll()

    def _anchor(self) -> tuple[int, int] | None:
        """(id, верх) первой видимой карточки; в самом начале списка — None."""
        if not self.verticalScrollBar().value():
            return None
        for row in range(self.count()):
            rect = self.visualItemRect(self.item(row))
            if rect.bottom() > 0:
                return self.item(row).data(ID_ROLE), rect.top()
        return None

    def load_more(self, count: int = BATCH) -> None:
        """Добавляет следующие карточки, не трогая место прокрутки.

        Вставка сама двигает полосу прокрутки. Без защиты это вызывало подгрузку изнутри
        подгрузки: список прыгал в начало, а карточки появлялись по два раза.
        """
        if self._busy:
            return
        self._busy = True
        bar = self.verticalScrollBar()
        value = bar.value()
        self.setUpdatesEnabled(False)
        try:
            for clip in self.clips[self.count():self.count() + count]:
                self._insert(self.count(), clip)
            self.doItemsLayout()
            bar.setValue(value)
        finally:
            self.setUpdatesEnabled(True)
            self._busy = False

    def _insert(self, row: int, clip) -> None:
        item = QListWidgetItem()
        item.setData(ID_ROLE, clip["id"])
        self.insertItem(row, item)
        self._fill_item(item, clip)

    def _fill_item(self, item: QListWidgetItem, clip) -> None:
        card = ClipCard(self.database, clip)
        card.rating.saved.connect(self.rated)
        item.setData(PATH_ROLE, clip["file_path"])
        item.setData(SIGNATURE_ROLE, _signature(clip))
        spoken = said(clip, 2000)
        item.setToolTip(clip["file_path"] + ("\n" + spoken if spoken else ""))
        card.ensurePolished()
        item.setSizeHint(QSize(CARD_WIDTH, card.sizeHint().height()))
        self.setItemWidget(item, card)

    def _remove(self, row: int) -> None:
        widget = self.itemWidget(self.item(row))
        self.takeItem(row)
        if widget is not None:
            widget.hide()
            widget.deleteLater()

    def card(self, row: int) -> ClipCard:
        return self.itemWidget(self.item(row))

    def _scrolled(self, value: int) -> None:
        if not self._busy and value >= self.verticalScrollBar().maximum() - 600 and self.count() < len(self.clips):
            self.load_more(BATCH // 2)
