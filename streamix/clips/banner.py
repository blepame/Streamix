"""MP4-баннер в середине клипа: кадр замирает, играет баннер, видео продолжается."""

from dataclasses import dataclass

from streamix.clips.composer import HEIGHT, WIDTH
from streamix.core.settings import Settings
from streamix.media.probe import MediaError, MediaInfo, probe


@dataclass(frozen=True)
class Banner:
    info: MediaInfo
    width: float = 0.9     # наибольшая ширина и высота области, доли кадра клипа
    height: float = 0.4
    x: float = 0.5
    y: float = 0.5
    volume: float = 1.0
    moment: float = 0.5    # где вставить: 0.5 — середина клипа

    def description(self) -> dict:
        return {"file": str(self.info.path), "duration": round(self.info.duration, 2),
                "width": self.width, "height": self.height, "x": self.x, "y": self.y,
                "volume": self.volume, "moment": self.moment}


def banner_from_settings(settings: Settings, ffprobe: str) -> Banner:
    """Баннер с настройками пользователя; MediaError, если файл не подходит."""
    from pathlib import Path

    if not settings.banner_path:
        raise MediaError("Файл баннера не выбран.")
    info = probe(ffprobe, Path(settings.banner_path))
    return Banner(
        info, settings.banner_width / 100, settings.banner_height / 100,
        settings.banner_x / 100, settings.banner_y / 100,
        settings.banner_volume / 100, settings.banner_moment / 100,
    )


def banner_graph(banner: Banner, duration: float, fps: float, has_audio: bool) -> tuple[str, float]:
    """Продолжение графа: из [base] и входа 1 делает [v] и [a]. Возвращает граф и итоговую длину."""
    freeze = max(round(banner.info.duration * fps), 1) / fps
    cut = min(max(round(duration * banner.moment * fps), 1), max(round(duration * fps) - 1, 1)) / fps
    box_width = max(int(WIDTH * banner.width / 2) * 2, 2)
    box_height = max(int(HEIGHT * banner.height / 2) * 2, 2)
    video = (
        f"[base]trim=end={duration:.4f},setpts=PTS-STARTPTS,fps={fps:.4f},split=2[v1][v2];"
        f"[v1]trim=end={cut:.4f},setpts=PTS-STARTPTS,"
        f"tpad=stop_mode=clone:stop_duration={freeze:.4f}[head];"
        f"[1:v:0]fps={fps:.4f},scale={box_width}:{box_height}:"
        "force_original_aspect_ratio=decrease:force_divisible_by=2,setsar=1,"
        f"setpts=PTS-STARTPTS+{cut:.4f}/TB[ad];"
        f"[head][ad]overlay=x=(W-w)*{banner.x:.4f}:y=(H-h)*{banner.y:.4f}:"
        f"enable='gte(t,{cut:.4f})':eof_action=repeat[shown];"
        f"[v2]trim=start={cut:.4f},setpts=PTS-STARTPTS[tail];"
        "[shown][tail]concat=n=2:v=1:a=0,format=yuv420p[v]"
    )
    form = "aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo"
    silence = "anullsrc=r=48000:cl=stereo,aformat=sample_fmts=fltp"
    main = f"[0:a:0]{form},apad" if has_audio else silence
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
