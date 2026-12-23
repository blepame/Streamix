"""Пресеты кадра 9:16 и их хранение. Все координаты и размеры — доли от 0 до 1."""

import json
import logging
import os
import re
from dataclasses import asdict, dataclass, fields, replace
from pathlib import Path

from streamix.core.twitch_url import parse_channel

log = logging.getLogger(__name__)

MODES = {
    "blur": "Весь кадр на фоне",
    "crop": "Кадрирование на весь экран",
    "game_cam": "Игра и веб-камера",
    "smart": "Умное кадрирование (по движению)",
}
RANGES = {
    "zoom": (1.0, 3.0), "x": (0.0, 1.0), "y": (0.0, 1.0),
    "crop_left": (0.0, 0.9), "crop_top": (0.0, 0.9),
    "crop_width": (0.1, 1.0), "crop_height": (0.1, 1.0),
    "cam_left": (0.0, 0.95), "cam_top": (0.0, 0.95),
    "cam_width": (0.05, 1.0), "cam_height": (0.05, 1.0), "cam_share": (0.2, 0.5),
    "title_size": (0.6, 1.6), "title_y": (0.0, 1.0),
    "title_seconds": (0.0, 60.0), "title_start": (0.0, 3600.0),
}


@dataclass(frozen=True)
class Preset:
    name: str = "Размытый фон"
    mode: str = "blur"
    zoom: float = 1.0
    x: float = 0.5          # положение видео по горизонтали: 0 — слева, 1 — справа
    y: float = 0.5
    background: str = "blur"  # blur или цвет #RRGGBB
    crop_left: float = 0.0    # область исходного кадра, которая идёт в клип
    crop_top: float = 0.0
    crop_width: float = 1.0
    crop_height: float = 1.0
    cam_left: float = 0.0     # где веб-камера на исходном кадре
    cam_top: float = 0.65
    cam_width: float = 0.25
    cam_height: float = 0.35
    cam_share: float = 0.35   # какую часть высоты клипа занимает камера
    cam_on_top: bool = True
    cam_image: str = ""       # картинка вместо веб-камеры; пусто — камера из кадра
    title: str = ""           # надпись на клипе, пустая — без неё
    title_size: float = 1.0
    title_y: float = 0.12     # высота надписи; с веб-камерой она стоит на стыке
    title_seconds: float = 0.0  # сколько секунд видна надпись; 0 — до конца клипа
    title_start: float = 0.0    # с какой секунды клипа; меняется на таймлайне редактора

    def normalized(self) -> "Preset":
        values = {}
        for item in fields(self):
            value = getattr(self, item.name)
            if item.name in RANGES:
                low, high = RANGES[item.name]
                ok = isinstance(value, (int, float)) and not isinstance(value, bool)
                value = min(max(float(value), low), high) if ok else item.default
            elif type(value) is not type(item.default):
                value = item.default
            values[item.name] = value
        if values["mode"] not in MODES:
            values["mode"] = "blur"
        if values["background"] != "blur" and not re.fullmatch(
            r"#[0-9a-fA-F]{6}", values["background"]
        ):
            values["background"] = "blur"
        # Области не должны выходить за кадр.
        for prefix in ("crop", "cam"):
            for position, size in (("left", "width"), ("top", "height")):
                values[f"{prefix}_{size}"] = min(
                    values[f"{prefix}_{size}"], 1.0 - values[f"{prefix}_{position}"]
                )
        values["name"] = values["name"].strip()[:60] or "Без названия"
        values["cam_image"] = values["cam_image"].strip()
        values["title"] = " ".join(values["title"].split())[:100]
        return Preset(**values)


BUILTIN = (
    Preset("Размытый фон", "blur"),
    Preset("Вертикальное кадрирование", "crop"),
    Preset("Игра и веб-камера", "game_cam"),
    Preset("Умное кадрирование", "smart"),
)
BUILTIN_NAMES = {preset.name for preset in BUILTIN}


def streamer_key(text: str) -> str:
    """Ник из поля ввода: можно вставить и ссылку на канал."""
    return (parse_channel(text) or text.strip()).casefold()


def bindings(settings) -> dict[str, str]:
    """Привязки «стример -> пресет» из настроек."""
    try:
        data = json.loads(settings.streamer_presets or "{}")
        return {str(nick): str(name) for nick, name in data.items()}
    except (ValueError, AttributeError):
        log.warning("Привязки пресетов к стримерам повреждены")
        return {}


def pack_bindings(value: dict[str, str]) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True) if value else ""


class PresetManager:
    """Встроенные пресеты можно менять и возвращать к исходным, свои — создавать и удалять."""

    def __init__(self, path: Path):
        self.path = path
        self._saved: dict[str, Preset] = {}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            known = {item.name for item in fields(Preset)}
            for entry in data:
                preset = Preset(**{k: v for k, v in entry.items() if k in known}).normalized()
                self._saved[preset.name] = preset
        except FileNotFoundError:
            pass
        except (OSError, ValueError, TypeError, AttributeError) as error:
            log.warning("Файл пресетов повреждён: %s", error)
            try:
                os.replace(path, path.with_suffix(".broken.json"))
            except OSError:
                log.exception("Не удалось сохранить копию пресетов")

    def names(self) -> list[str]:
        own = sorted(name for name in self._saved if name not in BUILTIN_NAMES)
        return [preset.name for preset in BUILTIN] + own

    def get(self, name: str) -> Preset:
        if name in self._saved:
            return self._saved[name]
        return next((p for p in BUILTIN if p.name == name), BUILTIN[0])

    def pick(self, settings, streamer: str = "") -> Preset:
        """Пресет для клипа стримера: привязанный к нему, иначе общий."""
        if settings.per_streamer_preset:
            name = bindings(settings).get(streamer_key(streamer))
            if name in self.names():
                return self.get(name)
        return self.get(settings.preset)

    def save(self, preset: Preset) -> Preset:
        preset = preset.normalized()
        self._saved[preset.name] = preset
        self._write()
        return preset

    def remove(self, name: str) -> None:
        """Удаляет свой пресет; встроенный возвращает к исходному виду."""
        self._saved.pop(name, None)
        self._write()

    def duplicate(self, name: str, new_name: str) -> Preset:
        return self.save(replace(self.get(name), name=new_name))

    def _write(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix(".tmp")
        data = [asdict(preset) for preset in self._saved.values()]
        temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(temporary, self.path)
