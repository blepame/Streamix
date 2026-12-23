"""Вырезание фрагмента и сохранение вертикального MP4."""

import logging
import os
import subprocess
import threading
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

from streamix.clips import overlays, smart, timeline
from streamix.clips.banner import Banner, banner_graph
from streamix.clips.composer import filter_graph
from streamix.clips.layers import Layer, Layers
from streamix.clips.presets import Preset
from streamix.clips.timeline import Segments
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


def cut_graph(segments: Segments, fps: float, has_audio: bool) -> tuple[str, float]:
    """Граф, склеивающий куски в [cutv] и [cuta], и длина результата. Время — от первого куска."""
    first = segments[0][0]
    # Границы по сетке кадров: картинка и звук режутся в одних и тех же местах.
    parts = [(round((a - first) * fps) / fps, round((b - first) * fps) / fps) for a, b in segments]
    half = 0.5 / fps
    keep = "+".join(f"gte(t,{a - half:.4f})*lt(t,{b - half:.4f})" for a, b in parts)
    graph = (f"[0:v:0]fps={fps:.4f}:start_time=0,select='{keep}',"
             f"setpts=N/({fps:.4f}*TB)[cutv];")
    if has_audio:
        count = len(parts)
        graph += (f"[0:a:0]aresample=48000:first_pts=0,asplit={count}"
                  + "".join(f"[s{i}]" for i in range(count)) + ";")
        for i, (a, b) in enumerate(parts):  # короткие затухания убирают щелчки на склейках
            graph += (f"[s{i}]atrim=start={a:.4f}:end={b:.4f},asetpts=PTS-STARTPTS,"
                      f"afade=t=in:d=0.01,afade=t=out:st={max(b - a - 0.01, 0):.4f}:d=0.01[p{i}];")
        graph += "".join(f"[p{i}]" for i in range(count)) + f"concat=n={count}:v=0:a=1[cuta];"
    return graph, sum(b - a for a, b in parts)


def mix_graph(sounds: list[Layer], first_input: int, duration: float,
              audio_source: str | None) -> str:
    """Граф, подмешивающий звуки дорожек к звуку клипа; результат — [mix]."""
    form = "aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo"
    main = (f"{audio_source}{form},apad" if audio_source
            else "anullsrc=r=48000:cl=stereo,aformat=sample_fmts=fltp")
    graph = f"{main},atrim=end={duration:.4f}[m0];"
    for number, layer in enumerate(sounds):
        length = min(layer.length, duration - layer.start)
        chain = [form, f"atrim=end={length:.4f}", "asetpts=PTS-STARTPTS",
                 f"volume={layer.volume:.3f}"]
        if layer.fade_in:
            chain.append(f"afade=t=in:d={layer.fade_in:.3f}")
        if layer.fade_out:
            chain.append(f"afade=t=out:st={max(layer.length - layer.fade_out, 0):.3f}"
                         f":d={layer.fade_out:.3f}")
        chain.append(f"adelay={round(layer.start * 1000)}:all=1")
        graph += f"[{first_input + number}:a:0]{','.join(chain)}[s{number}m];"
    names = "[m0]" + "".join(f"[s{number}m]" for number in range(len(sounds)))
    return graph + f"{names}amix=inputs={len(sounds) + 1}:duration=first:normalize=0[mix];"


def build_command(
    ffmpeg: str, info: MediaInfo, start: float, duration: float,
    output: Path, preset: Preset, encoder: str, banner: Banner | None = None,
    title: Path | None = None, camera: Path | None = None, plain: bool = False,
    segments: Segments | None = None, sounds: list[Layer] | None = None,
    pictures: list[tuple[Path, int, int, float, float]] | None = None, mute_main: bool = False,
) -> tuple[list[str], float]:
    """Команда и длительность результата.

    segments — куски исходника из редактора; start и duration тогда берутся из них.
    sounds — звуки дорожек; pictures — (PNG, x, y, с какой секунды, по какую) поверх кадра.
    """
    fps = min(info.fps, 60.0) if info.fps >= 1 else 30.0
    cut, video_source, audio_source = "", "[0:v:0]", "[0:a:0]"
    reading = duration + 1
    if segments:
        start = segments[0][0]
        reading = segments[-1][1] - start + 1
        cut, duration = cut_graph(segments, fps, info.has_audio)
        video_source, audio_source = "[cutv]", "[cuta]"
    # -ss перед -i: быстрый переход, при перекодировании точность сохраняется.
    command = [ffmpeg, "-y", "-ss", f"{start:.3f}"]
    if banner or segments:  # с запасом, чтобы не декодировать файл до конца; точно обрезает граф
        command += ["-t", f"{reading:.3f}"]
    command += ["-i", str(info.path)]
    total = duration

    # входы после видео идут по порядку: баннер, заголовок, картинка вместо камеры
    title_number = 1 + bool(banner)
    camera_number = title_number + bool(title)
    camera_label = f"[{camera_number}:v]" if camera else ""
    sounds, pictures = sounds or [], pictures or []
    picture_number = camera_number + bool(camera)
    sound_number = picture_number + len(pictures)

    def framed(output: str) -> str:
        """Кадр 9:16, поверх него заголовок и дорожки (всё это под баннером)."""
        if not pictures:
            return titled(output)
        graph, below = titled("[t0]"), "[t0]"
        for number, (_path, x, y, begin, end) in enumerate(pictures):
            above = f"[t{number + 1}]"
            graph += (f";{below}[{picture_number + number}:v]overlay={x}:{y}:"
                      f"enable='gte(t,{begin:.3f})*lt(t,{end:.3f})'{above}")
            below = above
        return graph + f";{below}format=yuv420p{output}"

    def titled(output: str) -> str:
        if plain:  # исходный кадр как есть, только пикселы, понятные TikTok
            return f"{video_source}setsar=1,format=yuv420p{output}"
        if not title:
            return filter_graph(preset, video_source, output, camera_label)
        times = []
        if preset.title_start:
            times.append(f"gte(t,{preset.title_start:g})")
        if preset.title_seconds:
            times.append(f"lte(t,{preset.title_start + preset.title_seconds:g})")
        shown = f":enable='{'*'.join(times)}'" if times else ""
        return (filter_graph(preset, video_source, "[framed]", camera_label)
                + f";[framed][{title_number}:v]overlay=0:0{shown},format=yuv420p{output}")

    if banner:
        command += [*banner.input_args(ffmpeg, fps), "-i", str(banner.info.path)]
    if title:
        command += ["-i", str(title)]
    if camera:  # неподвижная картинка: ограничена по длине, иначе кодирование не кончится
        command += ["-loop", "1", "-framerate", f"{fps:g}", "-t", f"{duration + 1:.3f}",
                    "-i", str(camera)]
    for path, *_ in pictures:
        command += ["-i", str(path)]
    for layer in sounds:
        command += ["-ss", f"{layer.offset:.3f}", "-t", f"{layer.length:.3f}", "-i", layer.path]
    has_audio = info.has_audio or bool(sounds)
    if sounds:
        cut += mix_graph(sounds, sound_number, duration,
                         audio_source if info.has_audio and not mute_main else None)
        audio_source = "[mix]"
    elif mute_main and info.has_audio:  # дорожка остаётся, но молчит
        cut += f"{audio_source}volume=0[muted];"
        audio_source = "[muted]"
    if banner:
        extension, total = banner_graph(banner, duration, fps, has_audio, audio_source)
        graph = cut + framed("[base]") + ";" + extension
        command += ["-filter_complex", graph, "-map", "[v]", "-map", "[a]"]
    else:
        command += ["-t", f"{duration:.3f}", "-filter_complex", cut + framed("[v]"), "-map", "[v]"]
        total = duration
        if has_audio:
            command += ["-map", "0:a:0" if audio_source == "[0:a:0]" else audio_source]
        if info.fps > 60:
            command += ["-r", "60"]
    if banner or has_audio:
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
    segments: Segments | None = None, low_priority: bool = False,
    layers: Layers = (), mute_main: bool = False,
) -> str:
    """Создаёт клип и возвращает использованный кодировщик: nvenc или software.

    Результат пишется во временный файл и получает своё имя только после проверки,
    поэтому недописанных MP4 в папке не остаётся.
    """
    cancel = cancel or threading.Event()
    if segments and len(segments) == 1:  # один кусок — это обычная вырезка
        (start, end), segments = segments[0], None
        duration = end - start
    if segments:
        start, duration = segments[0][0], timeline.length(segments)
    if start < 0 or start >= info.duration:
        raise MediaError("Начало клипа находится за пределами видео.")
    duration = min(duration, info.duration - start)
    if segments:
        segments = timeline.clean(segments, 0.0, info.duration)
        duration = timeline.length(segments)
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
    drawn: list[Path] = []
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
        sounds, pictures = [], []
        total_length = duration
        for layer in sorted(layers, key=lambda item: item.track):
            if layer.muted or layer.start >= total_length - 0.05:  # выключен или за концом
                continue
            if layer.kind == "sound":
                if not Path(layer.path).is_file():  # клип без музыки никто не просил
                    raise MediaError(f"Файл звука не найден: {layer.path}")
                sounds.append(layer)
                continue
            shown = overlays.picture(layer)
            if shown is None:
                if layer.kind == "text":
                    continue  # пустая надпись
                raise MediaError(f"Картинка не открывается: {layer.path}")
            image, x, y = shown
            path = output.with_name(f"{output.stem}.layer{len(pictures)}.part.png")
            drawn.append(path)
            if not image.save(str(path), "PNG"):
                raise MediaError("Не удалось подготовить картинку для клипа.")
            pictures.append((path, x, y, layer.start, layer.end))
        for encoder in encoders:
            command, total = build_command(
                ffmpeg, info, start, duration, partial, preset, encoder, banner,
                title if has_title else None, camera, plain, segments, sounds, pictures,
                mute_main,
            )
            try:
                run_ffmpeg(command, total, cancel, on_progress, low_priority)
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
        for path in drawn:
            path.unlink(missing_ok=True)
