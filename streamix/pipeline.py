"""Полный анализ локального видео: сигналы → события → клипы → библиотека."""

import json
import logging
import threading
from collections.abc import Callable
from dataclasses import asdict, dataclass, replace
from pathlib import Path

from streamix.analysis.audio import analyze_audio
from streamix.analysis.sounds import SoundClassifier, SoundModelError
from streamix.analysis.video import analyze_video
from streamix.clips.banner import Banner, banner_from_settings
from streamix.clips.presets import Preset
from streamix.clips.exporter import export_clip, free_name, make_thumbnail
from streamix.clips.naming import clip_folder, safe_name, stream_date
from streamix.core.database import Database, NewClip
from streamix.core.settings import Settings
from streamix.detection.calibration import Calibrator
from streamix.detection.events import Clip, confirmed, find_events, plan_clips
from streamix.detection.formula import clip_metrics, rescore
from streamix.media.probe import MediaError, MediaInfo
from streamix.media.runner import Cancelled
from streamix.media.ts import is_ts, repack

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class SavedClip:
    clip: Clip
    path: Path
    clip_id: int


@dataclass
class Report:
    events: int = 0
    saved: int = 0
    best_score: int = 0
    cancelled: bool = False
    unconfirmed: int = 0  # выше порога, но без смеха, крика и чата
    warning: str = ""


def optional_banner(settings: Settings, ffprobe: str) -> tuple[Banner | None, str]:
    """Баннер для новых клипов. Неподходящий файл не останавливает нарезку."""
    if not settings.banner_enabled:
        return None, ""
    try:
        return banner_from_settings(settings, ffprobe), ""
    except MediaError as error:
        log.warning("Баннер: %s", error)
        return None, f"Клипы сделаны без баннера. {error}"


def process_video(
    ffmpeg: str, ffprobe: str, info: MediaInfo, settings: Settings, streamer: str,
    preset: Preset, database_path: Path, cancel: threading.Event,
    on_progress: Callable[[str, float], None],
    on_clip: Callable[[SavedClip], None],
) -> Report:
    """Выполняется в фоновом потоке. on_progress получает этап и общую долю 0..1.

    Остановка не удаляет уже созданные клипы.
    """
    report = Report()
    try:
        on_progress("Анализ звука", 0.0)
        try:
            classifier = SoundClassifier()
        except SoundModelError as error:
            log.warning("%s", error)
            classifier = None
            report.warning = f"Смех и крик не распознавались. {error}"
        audio = analyze_audio(ffmpeg, info, cancel,
                              lambda p: on_progress("Анализ звука", p * 0.2), classifier)
        on_progress("Анализ изображения", 0.2)
        video = analyze_video(ffmpeg, info, cancel,
                              lambda p: on_progress("Анализ изображения", 0.2 + p * 0.4))
        events = find_events({
            "laugh": audio.laugh, "shout": audio.shout, "voice": audio.excitement,
            "surprise": audio.surprise, "video": video.change,
        }, context={"speech": audio.speech})
        series = (audio.loudness_db, audio.excitement, audio.speech, video.motion)
        if settings.scoring_mode == "new":
            events = rescore(events, series, info.duration)
        learner = Database(database_path)
        try:
            events = Calibrator(learner.answers()).apply(events)
        finally:
            learner.close()
        report.events = len(events)
        report.best_score = max((e.score for e in events), default=0)
        if settings.require_evidence:
            report.unconfirmed = sum(
                e.score >= settings.interest_threshold and not confirmed(e) for e in events
            )
        clips = plan_clips(
            events, audio.loudness_db, info.duration, settings.interest_threshold,
            settings.clip_min_seconds, settings.clip_max_seconds,
            settings.pre_roll_seconds, settings.post_roll_seconds, settings.require_evidence,
        )
        banner, banner_warning = optional_banner(settings, ffprobe)
        report.warning = f"{report.warning} {banner_warning}".strip()
        streamer = safe_name(streamer)
        day = stream_date(info.path)
        folder = clip_folder(settings.library_root, streamer, day)
        database = Database(database_path)  # соединение SQLite нельзя делить между потоками
        export_info, repacked = info, None
        try:
            if clips and is_ts(info.path):
                on_progress("Подготовка записи", 0.6)
                repacked = folder / f"{streamer}_{day}.repack.part.mp4"
                folder.mkdir(parents=True, exist_ok=True)
                repack(ffmpeg, info.path, repacked, info.duration, cancel)
                export_info = replace(info, path=repacked)
            for number, clip in enumerate(clips):
                stage = f"Создание клипа {number + 1} из {len(clips)}"
                target = free_name(folder, f"{streamer}_{day}")
                length = clip.end - clip.start
                export_clip(
                    ffmpeg, ffprobe, export_info, clip.start, length, target, preset,
                    settings.encoder, cancel,
                    lambda p: on_progress(stage, 0.6 + 0.4 * (number + p) / len(clips)),
                    banner,
                )
                total = length + (banner.info.duration if banner else 0)
                clip_id = database.add_clip(NewClip(
                    streamer=streamer, title=target.stem, file_path=str(target),
                    stream_date=day, duration=total, size_bytes=target.stat().st_size,
                    score=clip.event.score, event_start=clip.event.start,
                    event_end=clip.event.end, preset_name=preset.name,
                    preset_json=json.dumps(asdict(preset), ensure_ascii=False),
                    source_path=str(info.path), source_start=clip.start, source_duration=length,
                    banner_info=banner.description() if banner else None,
                    thumbnail_path=make_thumbnail(ffmpeg, target, total, settings.library_root),
                    features=clip.event.features,
                    metrics={**clip_metrics(clip.start, clip.end, *series),
                             "mode": settings.scoring_mode},
                ))
                report.saved += 1
                on_clip(SavedClip(clip, target, clip_id))
        finally:
            database.close()
            if repacked:
                repacked.unlink(missing_ok=True)
        on_progress("Готово", 1.0)
    except Cancelled:
        report.cancelled = True
    return report
