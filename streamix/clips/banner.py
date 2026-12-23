"""Баннер в середине клипа: кадр замирает, играет баннер, видео продолжается.

Баннер может быть видео, анимацией или картинкой. Прозрачный фон файла (WebM с альфой,
MOV ProRes 4444 / Animation, PNG, GIF) сохраняется, а однотонный фон (green screen)
можно убрать ключом по цвету. Один и тот же фильтр работает в экспорте и в предпросмотре.
"""

import re
import subprocess
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

from streamix.clips.composer import HEIGHT, WIDTH
from streamix.core.environment import NO_WINDOW
from streamix.core.settings import Settings
from streamix.media.probe import MediaError, MediaInfo, probe

FILE_FILTER = (
    "Баннеры (*.mp4 *.webm *.mov *.mkv *.gif *.png *.apng *.webp *.jpg *.jpeg);;"
    "Видео (*.mp4 *.webm *.mov *.mkv);;Картинки и анимации (*.png *.apng *.gif *.webp *.jpg *.jpeg);;"
    "Все файлы (*)"
)
# Внутренний декодер VP8/VP9 в FFmpeg выбрасывает прозрачность WebM, libvpx — сохраняет.
_ALPHA_DECODERS = {"vp8": "libvpx", "vp9": "libvpx-vp9"}


@lru_cache(maxsize=8)
def _decoders(ffmpeg: str) -> frozenset[str]:
    try:
        text = subprocess.run(
            [ffmpeg, "-hide_banner", "-decoders"], capture_output=True, timeout=30,
            creationflags=NO_WINDOW,
        ).stdout.decode("utf-8", "replace")
    except (OSError, subprocess.SubprocessError):
        return frozenset()
    return frozenset(line.split()[1] for line in text.splitlines()
                     if len(line.split()) > 1 and line.lstrip().startswith("V"))


@dataclass(frozen=True)
class Keying:
    """Удаление однотонного фона. Пустой цвет — ключ выключен."""
    color: str = ""          # #RRGGBB
    similarity: float = 0.15  # насколько далёкие от цвета пикселы тоже становятся прозрачными
    blend: float = 0.05       # мягкость края

    @property
    def enabled(self) -> bool:
        return bool(re.fullmatch(r"#[0-9a-fA-F]{6}", self.color))

    def despill(self) -> str:
        """Тип подавления цветной каймы: только для зелёного и синего фона."""
        red, green, blue = (int(self.color[i:i + 2], 16) for i in (1, 3, 5))
        if green > max(red, blue):
            return "green"
        if blue > max(red, green):
            return "blue"
        return ""


@dataclass(frozen=True)
class Banner:
    info: MediaInfo
    width: float = 0.9     # наибольшая ширина и высота области, доли кадра клипа
    height: float = 0.4
    x: float = 0.5
    y: float = 0.5
    volume: float = 1.0
    moment: float = 0.5    # где вставить: 0.5 — середина клипа
    keying: Keying = field(default_factory=Keying)
    still_seconds: float = 3.0  # сколько показывать неподвижную картинку

    @property
    def still(self) -> bool:
        return self.info.duration <= 0

    @property
    def duration(self) -> float:
        return self.still_seconds if self.still else self.info.duration

    @property
    def keyed(self) -> bool:
        """Ключ нужен, только если у файла нет своей прозрачности."""
        return self.keying.enabled and not self.info.alpha

    def input_args(self, ffmpeg: str, fps: float) -> list[str]:
        """Аргументы перед -i баннера."""
        if self.still:
            return ["-loop", "1", "-framerate", f"{fps:g}", "-t", f"{self.duration:.3f}"]
        decoder = _ALPHA_DECODERS.get(self.info.video_codec)
        if self.info.alpha and decoder and decoder in _decoders(ffmpeg):
            return ["-c:v", decoder]
        return []

    def chain(self) -> str:
        """Фильтры баннера до масштабирования; результат всегда с альфа-каналом."""
        steps = []
        if self.keyed:
            key = self.keying
            steps.append(f"chromakey=color=0x{key.color[1:]}:similarity={key.similarity:.3f}:"
                         f"blend={key.blend:.3f}")
            if key.despill():
                steps.append(f"despill=type={key.despill()}")
        steps.append("format=rgba")
        return ",".join(steps)

    def description(self) -> dict:
        return {"file": str(self.info.path), "duration": round(self.duration, 2),
                "width": self.width, "height": self.height, "x": self.x, "y": self.y,
                "volume": self.volume, "moment": self.moment,
                "transparent": self.info.alpha, "key": self.keying.color if self.keyed else ""}


def keying_from_settings(settings: Settings) -> Keying:
    if not settings.banner_key:
        return Keying()
    return Keying(settings.banner_key_color, settings.banner_key_similarity / 100,
                  settings.banner_key_blend / 100)


def banner_from_settings(settings: Settings, ffprobe: str) -> Banner:
    """Баннер с настройками пользователя; MediaError, если файл не подходит."""
    if not settings.banner_path:
        raise MediaError("Файл баннера не выбран.")
    info = probe(ffprobe, Path(settings.banner_path))
    return Banner(
        info, settings.banner_width / 100, settings.banner_height / 100,
        settings.banner_x / 100, settings.banner_y / 100,
        settings.banner_volume / 100, settings.banner_moment / 100,
        keying_from_settings(settings), float(settings.banner_still_seconds),
    )


def banner_graph(banner: Banner, duration: float, fps: float, has_audio: bool,
                 audio_source: str = "[0:a:0]") -> tuple[str, float]:
    """Продолжение графа: из [base] и входа 1 делает [v] и [a]. Возвращает граф и итоговую длину."""
    freeze = max(round(banner.duration * fps), 1) / fps
    cut = min(max(round(duration * banner.moment * fps), 1), max(round(duration * fps) - 1, 1)) / fps
    box_width = max(int(WIDTH * banner.width / 2) * 2, 2)
    box_height = max(int(HEIGHT * banner.height / 2) * 2, 2)
    video = (
        f"[base]trim=end={duration:.4f},setpts=PTS-STARTPTS,fps={fps:.4f},split=2[v1][v2];"
        f"[v1]trim=end={cut:.4f},setpts=PTS-STARTPTS,"
        f"tpad=stop_mode=clone:stop_duration={freeze:.4f}[head];"
        f"[1:v:0]{banner.chain()},fps={fps:.4f},scale={box_width}:{box_height}:"
        "force_original_aspect_ratio=decrease:force_divisible_by=2,setsar=1,format=yuva420p,"
        f"setpts=PTS-STARTPTS+{cut:.4f}/TB[ad];"
        f"[head][ad]overlay=x=(W-w)*{banner.x:.4f}:y=(H-h)*{banner.y:.4f}:"
        f"enable='gte(t,{cut:.4f})':eof_action=repeat[shown];"
        f"[v2]trim=start={cut:.4f},setpts=PTS-STARTPTS[tail];"
        "[shown][tail]concat=n=2:v=1:a=0,format=yuv420p[v]"
    )
    form = "aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo"
    silence = "anullsrc=r=48000:cl=stereo,aformat=sample_fmts=fltp"
    main = f"{audio_source}{form},apad" if has_audio else silence
    advert = (f"[1:a:0]{form},volume={banner.volume:.3f},apad"
              if banner.info.has_audio else silence)
    audio = (
        f"{main},atrim=end={duration:.4f},asplit=2[m1][m2];"
        f"[m1]atrim=end={cut:.4f},asetpts=PTS-STARTPTS[a1];"
        f"{advert},atrim=end={freeze:.4f},asetpts=PTS-STARTPTS[a2];"
        f"[m2]atrim=start={cut:.4f},asetpts=PTS-STARTPTS[a3];"
        "[a1][a2][a3]concat=n=3:v=0:a=1[a]"
    )
    return f"{video};{audio}", duration + freeze
