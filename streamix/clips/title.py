"""Текстовый заголовок клипа.

Рисуется средствами Qt в прозрачную картинку размером с клип. Один и тот же код используют
предпросмотр и экспорт, поэтому надпись в готовом файле стоит там же, где на экране.
"""

from functools import lru_cache
from pathlib import Path

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QFont, QFontDatabase, QFontMetricsF, QImage, QPainter

from streamix.clips.composer import HEIGHT, WIDTH, camera_height
from streamix.clips.presets import Preset

FONT = Path(__file__).resolve().parents[1] / "assets" / "fonts" / "TikTokSans-VariableFont.ttf"
FONT_PIXELS = 58             # при размере 100 %
MAX_TEXT_WIDTH = WIDTH - 120
PAD_X, PAD_Y, RADIUS, MARGIN = 28, 14, 14, 24
# цвета самого видео, а не интерфейса: от темы они не зависят
PLATE, INK = "#ffffff", "#111111"


def center_y(preset: Preset) -> float:
    """В режиме с веб-камерой заголовок стоит на стыке камеры и игры."""
    if preset.mode == "game_cam":
        camera = camera_height(preset)
        return camera if preset.cam_on_top else HEIGHT - camera
    return HEIGHT * preset.title_y


@lru_cache(maxsize=1)
def _family() -> str:
    """TikTok Sans (лицензия OFL, файл лежит рядом с программой); нет файла — системный шрифт."""
    found = QFontDatabase.applicationFontFamilies(QFontDatabase.addApplicationFont(str(FONT)))
    return found[0] if found else "Segoe UI"


@lru_cache(maxsize=8)
def _draw(text: str, size: float, center: float) -> QImage:
    image = QImage(WIDTH, HEIGHT, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(Qt.GlobalColor.transparent)
    font = QFont(_family())
    font.setPixelSize(round(FONT_PIXELS * size))
    font.setWeight(QFont.Weight.Normal)
    metrics = QFontMetricsF(font)
    flags = int(Qt.AlignmentFlag.AlignHCenter) | int(Qt.TextFlag.TextWordWrap)
    box = metrics.boundingRect(QRectF(0, 0, MAX_TEXT_WIDTH, HEIGHT / 3), flags, text)
    width = min(box.width(), MAX_TEXT_WIDTH) + 2 * PAD_X
    height = box.height() + 2 * PAD_Y
    top = min(max(center - height / 2, MARGIN), HEIGHT - height - MARGIN)
    plate = QRectF((WIDTH - width) / 2, top, width, height)
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(PLATE))
    painter.drawRoundedRect(plate, RADIUS, RADIUS)
    painter.setPen(QColor(INK))
    painter.setFont(font)
    painter.drawText(plate.adjusted(PAD_X - 1, PAD_Y, -PAD_X + 1, -PAD_Y), flags, text)
    painter.end()
    return image


def title_image(preset: Preset) -> QImage | None:
    """Прозрачная картинка 1080×1920 с заголовком или None, если его нет."""
    if not preset.title:
        return None
    return _draw(preset.title, preset.title_size, center_y(preset))


def save_title(preset: Preset, path: Path) -> bool:
    image = title_image(preset)
    return image is not None and image.save(str(path), "PNG")
