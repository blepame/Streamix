"""Фильтры FFmpeg для вертикального кадра 9:16."""

from streamix.clips.presets import Preset

WIDTH, HEIGHT = 1080, 1920


def _even(value: float) -> int:
    return max(int(round(value / 2)) * 2, 2)


def _region(left: float, top: float, width: float, height: float) -> str:
    if (left, top, width, height) == (0.0, 0.0, 1.0, 1.0):
        return "null"
    return (f"crop=trunc(iw*{width:.4f}/2)*2:trunc(ih*{height:.4f}/2)*2:"
            f"iw*{left:.4f}:ih*{top:.4f}")


def _fill(width: int, height: int, zoom: float, x: float, y: float) -> str:
    """Заполняет прямоугольник целиком, лишнее обрезается."""
    return (
        f"scale={_even(width * zoom)}:{_even(height * zoom)}:"
        "force_original_aspect_ratio=increase:force_divisible_by=2:flags=lanczos,"
        f"crop={width}:{height}:(iw-ow)*{x:.4f}:(ih-oh)*{y:.4f},setsar=1"
    )


def camera_height(preset: Preset) -> int:
    return _even(HEIGHT * preset.cam_share)


def filter_graph(preset: Preset, source: str = "[0:v:0]", output: str = "[v]",
                 camera_image: str = "") -> str:
    """Граф фильтров от source до output. Режим smart заранее превращается в crop.

    camera_image — вход с картинкой, которая стоит вместо веб-камеры (только game_cam)."""
    region = _region(preset.crop_left, preset.crop_top, preset.crop_width, preset.crop_height)
    end = f"setsar=1,format=yuv420p{output}"
    if preset.mode in ("crop", "smart"):
        return f"{source}{region},{_fill(WIDTH, HEIGHT, preset.zoom, preset.x, preset.y)},{end}"
    if preset.mode == "game_cam":
        cam_height = camera_height(preset)
        camera = _region(preset.cam_left, preset.cam_top, preset.cam_width, preset.cam_height)
        order = "[cam][game]" if preset.cam_on_top else "[game][cam]"
        if camera_image:
            return (
                f"{camera_image}{_fill(WIDTH, cam_height, 1.0, 0.5, 0.5)},format=yuv420p[cam];"
                f"{source}{region},{_fill(WIDTH, HEIGHT - cam_height, preset.zoom, preset.x, preset.y)}[game];"
                f"{order}vstack=inputs=2:shortest=1,{end}"
            )
        return (
            f"{source}split=2[a][b];"
            f"[a]{camera},{_fill(WIDTH, cam_height, 1.0, 0.5, 0.5)}[cam];"
            f"[b]{region},{_fill(WIDTH, HEIGHT - cam_height, preset.zoom, preset.x, preset.y)}[game];"
            f"{order}vstack=inputs=2,{end}"
        )
    if preset.mode == "blur":
        if preset.background == "blur":
            # Фон размывается в уменьшенном размере: это в разы быстрее.
            background = ("scale=270:480:force_original_aspect_ratio=increase,crop=270:480,"
                          f"gblur=sigma=8,eq=brightness=-0.08,scale={WIDTH}:{HEIGHT},setsar=1")
        else:
            background = (f"scale={WIDTH}:{HEIGHT},setsar=1,"
                          f"drawbox=color=0x{preset.background[1:]}:t=fill")
        return (
            f"{source}{region},split=2[back][front];"
            f"[back]{background}[bg];"
            f"[front]scale={_even(WIDTH * preset.zoom)}:{_even(HEIGHT * preset.zoom)}:"
            "force_original_aspect_ratio=decrease:force_divisible_by=2:flags=lanczos,setsar=1[fg];"
            # При увеличении видео шире кадра: смещение становится отрицательным.
            f"[bg][fg]overlay=x=(W-w)*{preset.x:.4f}:y=(H-h)*{preset.y:.4f},{end}"
        )
    raise ValueError(f"Неизвестный режим кадрирования: {preset.mode}")
