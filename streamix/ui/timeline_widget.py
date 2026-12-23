"""Таймлайн редактора: кадры и звуковая дорожка тех кусков, что идут в клип.

Куски стоят вплотную, как после удаления со сдвигом в монтажных программах. Края тянутся мышью,
щелчок ставит указатель, Ctrl + колесо меняет масштаб, колесо листает.
"""

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPalette, QPen, QPolygonF
from PySide6.QtWidgets import QSizePolicy, QWidget

from streamix.clips import timeline

RULER, VIDEO, WAVE = 22, 56, 40
MARGIN, GRIP = 8, 7
PEAK_STEP = 0.05  # секунд звука на один столбик


class TimelineWidget(QWidget):
    seeked = Signal(float)                  # указатель переставили (время на ленте клипа)
    selected = Signal(int)
    edge_moved = Signal(int, bool, float)   # кусок, левый ли край, новое время в исходнике
    peeked = Signal(float)                  # во время подрезки: какой кадр исходника показать

    def __init__(self):
        super().__init__()
        self.segments: timeline.Segments = ()
        self.low, self.high = 0.0, 0.0
        self.playhead = 0.0
        self.current = -1
        self.zoom = 1.0
        self.offset = 0.0          # с какой секунды ленты начинается видимая часть
        self.thumbs: list = []     # (секунда исходника, QImage)
        self.peaks = None          # громкость 0..1 по отрезкам PEAK_STEP от low
        self._drag = None          # (кусок, левый, x, край, куски до начала, масштаб)
        self._scrubbing = False
        self.setMinimumHeight(RULER + VIDEO + WAVE + 6)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setMouseTracking(True)

    def set_segments(self, segments: timeline.Segments) -> None:
        self.segments = segments
        self.current = min(self.current, len(segments) - 1)
        self.playhead = min(self.playhead, timeline.length(segments))
        self.update()

    def set_media(self, thumbs: list, peaks) -> None:
        self.thumbs, self.peaks = thumbs, peaks
        self.update()

    def set_playhead(self, moment: float) -> None:
        self.playhead = min(max(moment, 0.0), timeline.length(self.segments))
        visible = self._usable() / self._scale()
        if not self.offset <= self.playhead <= self.offset + visible:
            self.offset = max(self.playhead - visible * 0.1, 0.0)
        self.update()

    # --- геометрия

    def _usable(self) -> float:
        return max(self.width() - 2 * MARGIN, 1)

    def _scale(self) -> float:
        """Пикселей в секунде. Справа остаётся место, чтобы растянуть клип мышью."""
        if self._drag:
            return self._drag[5]
        return self._usable() * 0.9 * self.zoom / max(timeline.length(self.segments), 1.0)

    def _x(self, moment: float) -> float:
        return MARGIN + (moment - self.offset) * self._scale()

    def _moment(self, x: float) -> float:
        return self.offset + (x - MARGIN) / self._scale()

    def boxes(self) -> list[tuple[float, float]]:
        """(левый, правый) край каждого куска в пикселях."""
        result, passed = [], 0.0
        for start, end in self.segments:
            result.append((self._x(passed), self._x(passed + end - start)))
            passed += end - start
        return result

    def _edge_at(self, x: float, y: float) -> tuple[int, bool] | None:
        if y < RULER:
            return None
        for number, (left, right) in enumerate(self.boxes()):
            if abs(x - right) <= GRIP and x <= right:
                return number, False
            if abs(x - left) <= GRIP and x >= left:
                return number, True
        return None

    # --- мышь

    def mousePressEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton or not self.segments:
            return
        x, y = event.position().x(), event.position().y()
        edge = self._edge_at(x, y)
        if edge:
            number, left = edge
            value = self.segments[number][0 if left else 1]
            self._drag = (number, left, x, value, self.segments, self._scale())
            self._select(number)
            return
        if y >= RULER:
            for number, (left, right) in enumerate(self.boxes()):
                if left <= x < right:
                    self._select(number)
        self._scrubbing = True
        self._scrub(x)

    def mouseMoveEvent(self, event):
        x = event.position().x()
        if self._drag:
            number, left, origin, value, before, scale = self._drag
            moved = value + (x - origin) / scale
            self.segments = timeline.move_edge(before, number, left, moved, self.low, self.high)
            self.peeked.emit(self.segments[number][0 if left else 1])
            self.update()
        elif self._scrubbing:
            self._scrub(x)
        else:
            self.setCursor(
                Qt.CursorShape.SizeHorCursor if self._edge_at(x, event.position().y())
                else Qt.CursorShape.ArrowCursor)

    def mouseReleaseEvent(self, event):
        if self._drag:
            number, left, _x, _value, before, _scale = self._drag
            value = self.segments[number][0 if left else 1]
            self._drag, self.segments = None, before
            self.edge_moved.emit(number, left, value)
            self.update()
        self._scrubbing = False

    def wheelEvent(self, event):
        steps = event.angleDelta().y() / 120
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            anchor = self._moment(event.position().x())
            self.zoom = min(max(self.zoom * 1.25 ** steps, 1.0), 20.0)
            self.offset = max(anchor - (event.position().x() - MARGIN) / self._scale(), 0.0)
        else:
            step = self._usable() / self._scale() * 0.1
            self.offset = max(self.offset - steps * step, 0.0)
        if self.zoom == 1.0:
            self.offset = 0.0
        self.update()
        event.accept()

    def _scrub(self, x: float) -> None:
        self.set_playhead(self._moment(x))
        self.seeked.emit(self.playhead)

    def _select(self, number: int) -> None:
        self.current = number
        self.selected.emit(number)
        self.update()

    # --- рисование

    def paintEvent(self, _event):
        palette = self.palette()
        role = QPalette.ColorRole
        text, accent = palette.color(role.WindowText), palette.color(role.Highlight)
        painter = QPainter(self)
        painter.fillRect(self.rect(), palette.color(role.Base))
        total = timeline.length(self.segments)
        scale = self._scale()
        step = next((s for s in (1, 2, 5, 10, 15, 30, 60, 120, 300) if s * scale >= 56), 600)
        painter.setPen(QPen(text, 1))
        moment = int(self.offset // step) * step
        while self._x(moment) < self.width():
            x = self._x(moment)
            painter.drawLine(QPointF(x, RULER - 5), QPointF(x, RULER))
            painter.drawText(QPointF(x + 3, RULER - 8), f"{int(moment) // 60}:{int(moment) % 60:02}")
            moment += step
        shade = QColor(accent)
        shade.setAlpha(70)
        for number, ((left, right), (start, end)) in enumerate(zip(self.boxes(), self.segments)):
            if right < 0 or left > self.width():
                continue
            box = QRectF(left, RULER, max(right - left - 1, 1), VIDEO + WAVE)
            painter.fillRect(box, palette.color(role.Button))
            painter.save()
            painter.setClipRect(box)
            self._paint_thumbs(painter, box, start, scale)
            self._paint_wave(painter, box, start, scale, accent)
            if number == self.current:
                painter.fillRect(box, shade)
            painter.restore()
            painter.setPen(QPen(accent if number == self.current else palette.color(role.Mid), 2))
            painter.drawRoundedRect(box.adjusted(1, 1, -1, -1), 3, 3)
        head = self._x(min(self.playhead, total))
        painter.setPen(QPen(text, 2))
        painter.drawLine(QPointF(head, 0), QPointF(head, self.height()))
        painter.setBrush(text)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawPolygon(QPolygonF([
            QPointF(head - 5, 0), QPointF(head + 5, 0), QPointF(head, 8),
        ]))

    def _paint_thumbs(self, painter, box: QRectF, start: float, scale: float) -> None:
        if not self.thumbs:
            return
        width = VIDEO * 16 / 9
        x = box.left()
        x += max(int(-x // width), 0) * width  # невидимое слева не рисуется
        while x < min(box.right(), self.width()):
            source = start + (x - box.left() + width / 2) / scale
            image = min(self.thumbs, key=lambda item: abs(item[0] - source))[1]
            painter.drawImage(QRectF(x, box.top(), width, VIDEO), image)
            x += width

    def _paint_wave(self, painter, box: QRectF, start: float, scale: float, color: QColor) -> None:
        if self.peaks is None or not len(self.peaks):
            return
        middle = box.top() + VIDEO + WAVE / 2
        painter.setPen(QPen(color, 1))
        for x in range(int(max(box.left(), 0)), int(min(box.right(), self.width())), 2):
            first = int((start + (x - box.left()) / scale - self.low) / PEAK_STEP)
            last = max(int((start + (x + 2 - box.left()) / scale - self.low) / PEAK_STEP), first + 1)
            part = self.peaks[max(first, 0):max(last, 0)]
            if len(part):
                half = float(part.max()) * (WAVE / 2 - 3)
                painter.drawLine(QPointF(x, middle - half), QPointF(x, middle + half))
