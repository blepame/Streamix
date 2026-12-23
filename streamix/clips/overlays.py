"""Картинки и надписи дорожек. Один и тот же код для предпросмотра и готового клипа."""

import os
from functools import lru_cache

from PySide6.QtCore import Qt
from PySide6.QtGui import QImage

from streamix.clips.composer import HEIGHT, WIDTH
from streamix.clips.layers import Layer
from streamix.clips.title import text_plate


@lru_cache(maxsize=16)
def _load(path: str, modified: float) -> QImage | None:
    image = QImage(path)
    return None if image.isNull() else image


@lru_cache(maxsize=16)
def _sized(path: str, modified: float, width: int) -> QImage | None:
    image = _load(path, modified)
    if image is None:
        return None
    return image.scaledToWidth(width, Qt.TransformationMode.SmoothTransformation)


def picture(layer: Layer) -> tuple[QImage, int, int] | None:
    """(картинка в размере клипа 1080×1920, левый край, верх) или None, если файла нет."""
    if layer.kind == "text":
        image = text_plate(layer.text, layer.size) if layer.text.strip() else None
    else:
        try:
            modified = os.stat(layer.path).st_mtime
        except OSError:
            return None
        image = _sized(layer.path, modified, max(round(WIDTH * layer.size), 2))
    if image is None:
        return None
    return (image, round(WIDTH * layer.x - image.width() / 2),
            round(HEIGHT * layer.y - image.height() / 2))
