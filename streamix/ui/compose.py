"""Кадр 9:16 для предпросмотра средствами Qt.

Повторяет геометрию clips/composer.py и clips/banner.py, но работает мгновенно:
ползунки двигают картинку без повторного запуска FFmpeg.
"""

import os
from dataclasses import dataclass
from functools import lru_cache

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QImage, QPainter, QPen

from streamix.clips.presets import Preset
from streamix.clips.title import title_image

WIDTH, HEIGHT = 540, 960  # половина клипа 1080×1920


@dataclass(frozen=True)
class Placement:
    width: float
    height: float
    x: float
    y: float


def image_from_rgb(data: bytes, width: int, height: int) -> QImage:
    """Кадр RGB или, если байтов на пиксел четыре, RGBA с прозрачностью."""
    if len(data) == width * height * 4:
        return QImage(data, width, height, width * 4, QImage.Format.Format_RGBA8888).copy()
    return QImage(data, width, height, width * 3, QImage.Format.Format_RGB888).copy()


def placeholder() -> QImage:
    """Образец кадра 16:9 с сеткой: на нём задают веб-камеру, пока нет своего видео."""
    image = QImage(960, 540, QImage.Format.Format_RGB32)
    image.fill(QColor("#262935"))
    painter = QPainter(image)
    painter.setPen(QPen(QColor("#4a4f63"), 2))
    for number in range(1, 10):
        painter.drawLine(number * 96, 0, number * 96, 540)
        painter.drawLine(0, number * 54, 960, number * 54)
    painter.setPen(QColor("#c9ccd8"))
    font = painter.font()
    font.setPixelSize(34)
    painter.setFont(font)
    painter.drawText(image.rect(), Qt.AlignmentFlag.AlignCenter, "Образец кадра стрима 16:9")
    painter.end()
    return image


@lru_cache(maxsize=4)
def _load(path: str, modified: float) -> QImage | None:
    image = QImage(path)
    return None if image.isNull() else image


def _picture(path: str) -> QImage | None:
    """Картинка вместо камеры; файл перечитывается, если его заменили."""
    try:
        return _load(path, os.stat(path).st_mtime) if path else None
    except OSError:
        return None


def _region(image: QImage, left: float, top: float, width: float, height: float) -> QRectF:
    return QRectF(image.width() * left, image.height() * top,
                  image.width() * width, image.height() * height)


def _fill(painter, image, source: QRectF, target: QRectF, zoom=1.0, x=0.5, y=0.5) -> None:
    """Заполняет target целиком частью source, лишнее обрезается."""
    scale = max(target.width() * zoom / source.width(), target.height() * zoom / source.height())
    width, height = source.width() * scale, source.height() * scale
    painter.save()
    painter.setClipRect(target)
    painter.drawImage(QRectF(
        target.x() - (width - target.width()) * x, target.y() - (height - target.height()) * y,
        width, height,
    ), image, source)
    painter.restore()


def compose(
    source: QImage | None, preset: Preset,
    banner: QImage | None = None, placement: Placement | None = None,
    overlays: list | None = None,
) -> QImage:
    canvas = QImage(WIDTH, HEIGHT, QImage.Format.Format_RGB32)
    canvas.fill(QColor("#101116"))
    painter = QPainter(canvas)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    full = QRectF(0, 0, WIDTH, HEIGHT)
    if source is not None:
        region = _region(source, preset.crop_left, preset.crop_top,
                         preset.crop_width, preset.crop_height)
        if preset.mode in ("crop", "smart"):
            _fill(painter, source, region, full, preset.zoom, preset.x, preset.y)
        elif preset.mode == "game_cam":
            camera_height = HEIGHT * preset.cam_share
            camera = QRectF(0, 0 if preset.cam_on_top else HEIGHT - camera_height,
                            WIDTH, camera_height)
            game = QRectF(0, camera_height if preset.cam_on_top else 0,
                          WIDTH, HEIGHT - camera_height)
            picture = _picture(preset.cam_image)
            if picture is not None:
                _fill(painter, picture, QRectF(picture.rect()), camera)
            else:
                _fill(painter, source, _region(source, preset.cam_left, preset.cam_top,
                                               preset.cam_width, preset.cam_height), camera)
            _fill(painter, source, region, game, preset.zoom, preset.x, preset.y)
        else:
            if preset.background == "blur":
                # Размытие имитируется сильным уменьшением и растяжением.
                small = source.copy(region.toRect()).scaled(
                    27, 48, Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                    Qt.TransformationMode.SmoothTransformation,
                )
                _fill(painter, small, QRectF(small.rect()), full)
                painter.fillRect(full, QColor(0, 0, 0, 45))
            else:
                painter.fillRect(full, QColor(preset.background))
            scale = min(WIDTH * preset.zoom / region.width(),
                        HEIGHT * preset.zoom / region.height())
            width, height = region.width() * scale, region.height() * scale
            painter.drawImage(QRectF((WIDTH - width) * preset.x, (HEIGHT - height) * preset.y,
                                     width, height), source, region)
    title = title_image(preset)
    if title is not None:
        painter.drawImage(full, title)
    for image, left, top in overlays or ():  # дорожки: размеры заданы для клипа 1080×1920
        half = WIDTH / 1080
        painter.drawImage(QRectF(left * half, top * half,
                                 image.width() * half, image.height() * half), image)
    if banner is not None and placement is not None:
        scale = min(WIDTH * placement.width / banner.width(),
                    HEIGHT * placement.height / banner.height())
        width, height = banner.width() * scale, banner.height() * scale
        painter.drawImage(QRectF((WIDTH - width) * placement.x, (HEIGHT - height) * placement.y,
                                 width, height), banner)
    painter.end()
    return canvas
