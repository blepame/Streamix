"""Настройки пользователя, сохраняемые между запусками."""

import json
import logging
import os
import re
from dataclasses import asdict, dataclass, fields, replace
from pathlib import Path

log = logging.getLogger(__name__)

ENCODERS = ("auto", "nvenc", "software")

# Допустимые диапазоны числовых настроек.
LIMITS = {
    "interest_threshold": (0, 100),
    "clip_min_seconds": (5, 120),
    "clip_max_seconds": (5, 120),
    "pre_roll_seconds": (0, 30),
    "post_roll_seconds": (0, 30),
    "banner_width": (10, 100),
    "banner_height": (5, 100),
    "banner_x": (0, 100),
    "banner_y": (0, 100),
    "banner_volume": (0, 200),
    "banner_moment": (10, 90),
    "banner_key_similarity": (1, 60),
    "banner_key_blend": (0, 50),
    "banner_still_seconds": (1, 30),
    "preview_volume": (0, 100),
}


@dataclass(frozen=True)
class Settings:
    library_root: str = ""
    interest_threshold: int = 40
    clip_min_seconds: int = 15
    clip_max_seconds: int = 30
    pre_roll_seconds: int = 6
    post_roll_seconds: int = 4
    encoder: str = "auto"
    ffmpeg_dir: str = ""
    window_geometry: str = ""
    preset: str = "Размытый фон"
    banner_enabled: bool = False
    banner_path: str = ""
    banner_width: int = 90
    banner_height: int = 40
    banner_x: int = 50
    banner_y: int = 50
    banner_volume: int = 100
    banner_moment: int = 50
    banner_key: bool = False  # убирать однотонный фон баннера (green screen)
    banner_key_color: str = "#00ff00"
    banner_key_similarity: int = 15  # %, какие оттенки цвета ключа тоже прозрачны
    banner_key_blend: int = 5        # %, мягкость края
    banner_still_seconds: int = 3    # сколько секунд показывать баннер-картинку
    preview_volume: int = 60  # только предпросмотр, на клипы не влияет
    keep_sources: bool = True  # исходные фрагменты эфира для редактора клипов
    theme: str = "classic"
    performance_mode: bool = False  # без анимаций, для слабых компьютеров
    require_evidence: bool = True  # клип только при смехе, крике или реакции чата
    scoring_mode: str = "classic"  # classic, new (проверяемая) или chat (смех в чате)
    per_streamer: bool = False  # экспериментально: своя подстройка по оценкам у каждого стримера
    show_without_preset: bool = False  # просмотр клипа из исходника, в TikTok — по выбору
    editor_geometry: str = ""  # где и каким было окно нового редактора
    new_editor: bool = False  # новый редактор клипов с таймлайном вместо старого
    per_streamer_preset: bool = False  # у привязанных стримеров свой пресет 9:16
    streamer_presets: str = ""  # JSON: ник в нижнем регистре -> имя пресета
    local_streamer: str = "Local"
    speech_text: bool = False  # бета: расшифровка речи клипов
    wait_stream: bool = False  # ждать начала эфира и следующих эфиров, пока не нажат «Стоп»
    hide_low: bool = False  # в списке клипов не показывать оценки ниже порога
    ai_review: bool = False  # эксперимент: новые клипы оценивает ИИ Google (по ключу)
    ai_since: str = ""        # когда включили (UTC): более старые клипы не отправляются
    save_links: bool = False  # запоминать ссылки на эфиры между запусками
    saved_links: str = ""     # по одной в строке; пусто, пока save_links выключено
    check_updates: bool = True  # спрашивать GitHub о новой версии при запуске

    def normalized(self) -> "Settings":
        """Копия с исправленными типами и значениями вне диапазона."""
        values = {}
        for field in fields(self):
            value = getattr(self, field.name)
            if type(value) is not type(field.default):
                value = field.default
            if field.name in LIMITS:
                low, high = LIMITS[field.name]
                value = min(max(value, low), high)
            values[field.name] = value
        if values["scoring_mode"] not in ("classic", "new", "chat"):
            values["scoring_mode"] = "classic"
        if not re.fullmatch(r"#[0-9a-fA-F]{6}", values["banner_key_color"]):
            values["banner_key_color"] = "#00ff00"
        values["banner_key_color"] = values["banner_key_color"].lower()
        if values["encoder"] not in ENCODERS:
            values["encoder"] = "auto"
        values["clip_max_seconds"] = max(values["clip_max_seconds"], values["clip_min_seconds"])
        return Settings(**values)


class SettingsManager:
    def __init__(self, path: Path):
        self.path = path
        self.current = self._load()

    def _load(self) -> Settings:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                raise ValueError("ожидался объект JSON")
        except FileNotFoundError:
            return Settings()
        except (OSError, ValueError) as error:
            backup = self.path.with_suffix(".broken.json")
            log.warning("Настройки повреждены (%s), копия: %s", error, backup)
            try:
                os.replace(self.path, backup)
            except OSError:
                log.exception("Не удалось сохранить копию настроек")
            return Settings()
        known = {field.name for field in fields(Settings)}
        return Settings(**{k: v for k, v in data.items() if k in known}).normalized()

    def update(self, **changes) -> Settings:
        updated = replace(self.current, **changes).normalized()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix(".tmp")
        temporary.write_text(
            json.dumps(asdict(updated), ensure_ascii=False, indent=2), encoding="utf-8"
        )
        os.replace(temporary, self.path)
        self.current = updated
        return updated
