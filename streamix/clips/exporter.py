"""Вырезание фрагмента и сохранение вертикального MP4."""

import logging
import os
import subprocess
import threading
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

from streamix.clips import smart
from streamix.clips.banner import Banner, banner_graph
from streamix.clips.composer import filter_graph
from streamix.clips.presets import Preset
from streamix.clips.title import save_title
from streamix.core.environment import NO_WINDOW, nvenc_works
from streamix.media.ts import av_shift, is_ts, repack
from streamix.media.probe import MediaError, MediaInfo, probe
from streamix.media.runner import run_ffmpeg

log = logging.getLogger(__name__)

VIDEO_ARGS = {
    "nvenc": ["-c:v", "h264_nvenc", "-preset", "p6", "-rc", "vbr", "-cq", "17",
              "-b:v", "0", "-maxrate", "24M", "-bufsize", "48M"],
    "software": ["-c:v", "libx264", "-preset", "medium", "-crf", "16"],
}
THUMBNAIL_DIR = ".thumbnails"


def build_command(
    ffmpeg: str, info: MediaInfo, start: float, duration: float,
    output: Path, preset: Preset, encoder: str, banner: Banner | None = None,
    title: Path | None = None, camera: Path | None = None, plain: bool = False,
) -> tuple[list[str], float]:
    """Команда и длительность результата."""
    fps = min(info.fps, 60.0) if info.fps >= 1 else 30.0
    # -ss перед -i: быстрый переход, при перекодировании точность сохраняется.
    command = [ffmpeg, "-y", "-ss", f"{start:.3f}"]
    if banner:  # с запасом, чтобы не декодировать файл до конца; точно обрезает граф
        command += ["-t", f"{duration + 1:.3f}"]
    command += ["-i", str(info.path)]
    total = duration

    # входы после видео идут по порядку: баннер, заголовок, картинка вместо камеры
    title_number = 1 + bool(banner)
    camera_number = title_number + bool(title)
    camera_label = f"[{camera_number}:v]" if camera else ""

    def framed(output: str) -> str:
        """Кадр 9:16, поверх него заголовок (под баннером)."""
        if plain:  # исходный кадр как есть, только пикселы, понятные TikTok
            return f"[0:v:0]setsar=1,format=yuv420p{output}"
        if not title:
            return filter_graph(preset, output=output, camera_image=camera_label)
        shown = f":enable='lte(t,{preset.title_seconds:g})'" if preset.title_seconds else ""
        return (filter_graph(preset, output="[framed]", camera_image=camera_label)
                + f";[framed][{title_number}:v]overlay=0:0{shown},format=yuv420p{output}")

    if banner:
        command += [*banner.input_args(ffmpeg, fps), "-i", str(banner.info.path)]
    if title:
        command += ["-i", str(title)]
    if camera:  # неподвижная картинка: ограничена по длине, иначе кодирование не кончится
        command += ["-loop", "1", "-framerate", f"{fps:g}", "-t", f"{duration + 1:.3f}",
                    "-i", str(camera)]
    if banner:
        extension, total = banner_graph(banner, duration, fps, info.has_audio)
        graph = framed("[base]") + ";" + extension
        command += ["-filter_complex", graph, "-map", "[v]", "-map", "[a]"]
    else:
        command += ["-t", f"{duration:.3f}", "-filter_complex", framed("[v]"), "-map", "[v]"]
        if info.has_audio:
            command += ["-map", "0:a:0"]
        if info.fps > 60:
            command += ["-r", "60"]
    if banner or info.has_audio:
        command += ["-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2"]
    command += VIDEO_ARGS[encoder]
    return command + ["-movflags", "+faststart", "-f", "mp4", str(output)], total


def free_name(folder: Path, stem: str) -> Path:
    """Следующее свободное имя вида stem_001.mp4."""
    number = 1
    while (path := folder / f"{stem}_{number:03}.mp4").exists():
        number += 1
    return path


def make_thumbnail(ffmpeg: str, video: Path, duration: float, library_root: str) -> str | None:
    """Кадр из клипа для списка. Неудача не мешает сохранить клип."""
    target = Path(library_root) / THUMBNAIL_DIR / f"{video.stem}.jpg"
    # Видеодорожка бывает короче звуковой: тогда берём первый кадр.
    for moment in (duration * 0.4, 0.0):
        command = [ffmpeg, "-y", "-v", "error", "-ss", f"{moment:.3f}", "-i", str(video),
                   "-frames:v", "1", "-vf", "scale=360:640", str(target)]
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.unlink(missing_ok=True)
            subprocess.run(command, capture_output=True, timeout=60, check=True,
                           creationflags=NO_WINDOW)
        except (OSError, subprocess.SubprocessError) as error:
            log.warning("Миниатюра (%.1f с) не создана: %s", moment, error)
            continue
        if target.exists():
            return str(target)
    return None


def export_clip(
    ffmpeg: str, ffprobe: str, info: MediaInfo, start: float, duration: float,
    output: Path, preset: Preset, encoder_setting: str = "auto",
    cancel: threading.Event | None = None,
    on_progress: Callable[[float], None] | None = None,
    banner: Banner | None = None, plain: bool = False,
) -> str:
    """Создаёт клип и возвращает использованный кодировщик: nvenc или software.

    Результат пишется во временный файл и получает своё имя только после проверки,
    поэтому недописанных MP4 в папке не остаётся.
    """
    cancel = cancel or threading.Event()
    if start < 0 or start >= info.duration:
        raise MediaError("Начало клипа находится за пределами видео.")
    duration = min(duration, info.duration - start)
    if duration < 0.5:
        raise MediaError("Фрагмент слишком короткий.")
    if output.exists():
        raise MediaError(f"Файл уже существует: {output}")

    if encoder_setting == "software":
        encoders = ["software"]
    elif encoder_setting == "nvenc":
        if not nvenc_works(ffmpeg):
            raise MediaError("NVENC недоступен. Выберите в настройках «Авто» или «Программное».")
        encoders = ["nvenc"]
    else:
        encoders = ["nvenc", "software"] if nvenc_works(ffmpeg) else ["software"]

    output.parent.mkdir(parents=True, exist_ok=True)
    partial = output.with_name(output.stem + ".part.mp4")
    repacked = output.with_name(output.stem + ".repack.part.mp4")
    from_ts = is_ts(info.path)
    title = output.with_name(output.stem + ".title.part.png")
    try:
        if from_ts:  # иначе картинка отстанет от звука, см. media/ts.py
            info = replace(info, path=repack(ffmpeg, info.path, repacked, info.duration, cancel))
        if not plain:
            preset = smart.resolve(preset, ffmpeg, info, start, duration, cancel)
        camera = None
        if not plain and preset.mode == "game_cam" and preset.cam_image:
            if Path(preset.cam_image).is_file():
                camera = Path(preset.cam_image)
            else:  # клип важнее картинки: берём камеру из кадра
                log.warning("Картинка вместо камеры не найдена, беру камеру из кадра: %s",
                            preset.cam_image)
        has_title = not plain and save_title(preset, title)
        if preset.title and not has_title and not plain:
            raise MediaError("Не удалось нарисовать заголовок клипа.")
        for encoder in encoders:
            command, total = build_command(
                ffmpeg, info, start, duration, partial, preset, encoder, banner,
                title if has_title else None, camera, plain,
            )
            try:
                run_ffmpeg(command, total, cancel, on_progress)
                break
            except MediaError:
                if encoder == encoders[-1]:
                    raise
                log.warning("NVENC не справился, переключаюсь на программное кодирование")
        probe(ffprobe, partial)  # неполный или повреждённый файл вызовет ошибку
        shift = av_shift(ffprobe, partial)
        if abs(shift) > 0.1:
            if from_ts:
                raise MediaError(f"Картинка и звук клипа расходятся на {shift:.2f} с.")
            log.warning("Дорожки клипа расходятся на %.2f с: %s", shift, output.name)
        os.rename(partial, output)  # на Windows не перезаписывает существующий файл
        return encoder
    finally:
        partial.unlink(missing_ok=True)
        repacked.unlink(missing_ok=True)
        title.unlink(missing_ok=True)
