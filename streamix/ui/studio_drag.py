"""Что происходит с настройками кадра, когда слои двигают мышью прямо на предпросмотре.

Меняются те же поля пресета, что и ползунками, поэтому готовый клип собирается как обычно.
Координаты — в кадре предпросмотра compose.WIDTH × compose.HEIGHT.
"""

from dataclasses import replace

from streamix.clips.presets import Preset
from streamix.ui.compose import HEIGHT, WIDTH

DIVIDER, TITLE = 14, 40  # на каком расстоянии от стыка и надписи они захватываются


def _cam_top(preset: Preset) -> float:
    return 0 if preset.cam_on_top else HEIGHT * (1 - preset.cam_share)


def hit(preset: Preset, x: float, y: float) -> str:
    """Что под мышью: video, camera, divider или title."""
    if preset.mode == "game_cam":
        boundary = HEIGHT * (preset.cam_share if preset.cam_on_top else 1 - preset.cam_share)
        if abs(y - boundary) <= DIVIDER:
            return "divider"
        top = _cam_top(preset)
        if top <= y < top + HEIGHT * preset.cam_share:
            return "video" if preset.cam_image else "camera"
        return "video"
    if preset.title and abs(y - HEIGHT * preset.title_y) <= TITLE:
        return "title"
    return "video"


def _shift(value: float, moved: float, room: float) -> float:
    """Новое положение 0..1, если картинку сдвинули на moved пикселей при запасе room."""
    return min(max(value + moved / room, 0.0), 1.0) if abs(room) > 0.5 else value


def drag(preset: Preset, part: str, dx: float, dy: float, size: tuple[int, int]) -> Preset:
    """Пресет после переноса слоя part на (dx, dy); size — размер исходного кадра."""
    source_width, source_height = size
    if part == "title":
        return replace(preset, title_y=preset.title_y + dy / HEIGHT).normalized()
    if part == "divider":
        share = preset.cam_share + (dy if preset.cam_on_top else -dy) / HEIGHT
        return replace(preset, cam_share=share).normalized()
    if part == "camera":
        # Двигается содержимое окна камеры: выбранная область кадра едет в обратную сторону.
        scale = max(WIDTH / (preset.cam_width * source_width),
                    HEIGHT * preset.cam_share / (preset.cam_height * source_height))
        left = preset.cam_left - dx / scale / source_width
        top = preset.cam_top - dy / scale / source_height
        return replace(
            preset, cam_left=min(max(left, 0.0), 1 - preset.cam_width),
            cam_top=min(max(top, 0.0), 1 - preset.cam_height),
        ).normalized()
    width, height = preset.crop_width * source_width, preset.crop_height * source_height
    if preset.mode == "blur":
        scale = min(WIDTH * preset.zoom / width, HEIGHT * preset.zoom / height)
        room_x, room_y = WIDTH - width * scale, HEIGHT - height * scale
    else:
        tall = HEIGHT * (1 - preset.cam_share) if preset.mode == "game_cam" else HEIGHT
        scale = max(WIDTH * preset.zoom / width, tall * preset.zoom / height)
        room_x, room_y = WIDTH - width * scale, tall - height * scale
    return replace(preset, x=_shift(preset.x, dx, room_x),
                   y=_shift(preset.y, dy, room_y)).normalized()


def zoom(preset: Preset, part: str, steps: float) -> Preset:
    """Колесо мыши: крупнее (steps > 0) или мельче."""
    factor = 1.06 ** steps
    if part == "camera":
        width = min(max(preset.cam_width / factor, 0.05), 1.0)
        height = min(max(preset.cam_height / factor, 0.05), 1.0)
        left = preset.cam_left + (preset.cam_width - width) / 2
        top = preset.cam_top + (preset.cam_height - height) / 2
        return replace(
            preset, cam_width=width, cam_height=height,
            cam_left=min(max(left, 0.0), 1 - width), cam_top=min(max(top, 0.0), 1 - height),
        ).normalized()
    if part == "title":
        return replace(preset, title_size=preset.title_size * factor).normalized()
    return replace(preset, zoom=preset.zoom * factor).normalized()
