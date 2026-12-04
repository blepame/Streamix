"""Значки разделов боковой панели. Рисуются кодом, чтобы совпадать с цветом любой темы."""

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap, QPolygonF

SIZE = 20
SCALE = 4  # рисуется крупнее, чтобы не размываться при масштабе Windows


def _board(p: QPainter) -> None:
    for x, y in ((3, 3), (11, 3), (3, 11), (11, 11)):
        p.drawRect(QRectF(x, y, 6, 6))


def _analyze(p: QPainter) -> None:
    for x, half in ((3, 2), (6.5, 5), (10, 8), (13.5, 4), (17, 2)):
        p.drawLine(QPointF(x, 10 - half), QPointF(x, 10 + half))


def _clips(p: QPainter) -> None:
    p.drawRect(QRectF(5, 2, 10, 16))
    p.setBrush(p.pen().color())
    p.drawPolygon(QPolygonF([QPointF(8.5, 7), QPointF(12.5, 10), QPointF(8.5, 13)]))


def _presets(p: QPainter) -> None:
    for y, knob in ((5, 13), (10, 6), (15, 11)):
        p.drawLine(QPointF(2, y), QPointF(18, y))
        p.fillRect(QRectF(knob - 1.5, y - 2.5, 3, 5), p.pen().color())


def _settings(p: QPainter) -> None:
    p.drawEllipse(QPointF(10, 10), 5, 5)
    p.drawEllipse(QPointF(10, 10), 1.5, 1.5)
    p.translate(10, 10)
    for _ in range(8):
        p.drawLine(QPointF(0, -5.5), QPointF(0, -8))
        p.rotate(45)


DRAWINGS = (_board, _analyze, _clips, _presets, _settings)  # в порядке пунктов меню


def _pixmap(draw, color: str) -> QPixmap:
    pixmap = QPixmap(SIZE * SCALE, SIZE * SCALE)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.scale(SCALE, SCALE)
    painter.setPen(QPen(QColor(color), 1.6))
    draw(painter)
    painter.end()
    return pixmap


def icon(number: int, normal: str, selected: str) -> QIcon:
    result = QIcon()
    result.addPixmap(_pixmap(DRAWINGS[number], normal), QIcon.Mode.Normal)
    result.addPixmap(_pixmap(DRAWINGS[number], selected), QIcon.Mode.Selected)
    return result
