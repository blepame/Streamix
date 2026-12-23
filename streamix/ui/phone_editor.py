"""Редактор клипа для телефона: кадр и сохранение считает компьютер.

Методы вызываются из потоков сервера. База и окна живут в главном потоке, поэтому обращения
к ним идут через call, а долгая работа FFmpeg остаётся в потоке запроса или в фоне.

Правки общие с редактором на компьютере: если клип уже монтировали там (разрезы, дорожки),
телефон берёт тот же проект и меняет только то, что показывает.
"""

import hashlib
import json
import logging
import os
import threading
import time
from collections import OrderedDict
from dataclasses import asdict, replace
from pathlib import Path

from PySide6.QtCore import QBuffer, QByteArray, QIODevice, Qt
from PySide6.QtGui import QImage

from streamix.clips import layers as tracks
from streamix.clips import overlays, preview, smart, timeline
from streamix.clips.banner import Banner, banner_from_settings, keying_from_settings
from streamix.clips.exporter import export_clip, make_thumbnail
from streamix.clips.presets import MODES, RANGES, Preset
from streamix.core.environment import find_tool
from streamix.media.probe import MediaError, probe
from streamix.media.runner import Cancelled
from streamix.ui import workers
from streamix.ui.compose import Placement, compose, image_from_rgb
from streamix.ui.editor import preset_from_json, unavailable_reason

log = logging.getLogger(__name__)

# что телефон может менять в виде кадра; остальное берётся из клипа как есть
SLIDERS = ("zoom", "x", "y", "cam_share", "title_size", "title_y", "title_seconds")
MARGIN_SECONDS = 120.0   # насколько клип можно удлинить в каждую сторону
MIN_PIECE = 1.0
FRAME_WIDTH = 960
MAX_PICTURE = 2000       # пикселей по большей стороне у картинки с телефона
MAX_PIXELS = 40_000_000


def _jpeg(image: QImage, quality: int = 82) -> bytes:
    data = QByteArray()
    buffer = QBuffer(data)
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    image.save(buffer, "JPG", quality)
    return bytes(data)


class PhoneEditor:
    def __init__(self, database, library_page, call):
        self.database, self.page, self.call = database, library_page, call
        self.settings = library_page.settings
        self.presets = library_page.presets
        self.job = {"busy": False, "percent": 0, "message": "", "clip": 0, "done": 0}
        self._task = None
        self._cancel = threading.Event()
        self._frames: OrderedDict = OrderedDict()  # (файл, время) -> кадр
        self._lock = threading.Lock()
        self._media: dict = {}  # файл -> сведения ffprobe

    def stop(self) -> None:
        self._cancel.set()

    # --- что есть у клипа

    def _tools(self) -> tuple[str, str]:
        folder = self.settings.current.ffmpeg_dir
        ffmpeg, ffprobe = find_tool("ffmpeg", folder), find_tool("ffprobe", folder)
        if not ffmpeg or not ffprobe:
            raise ValueError("На компьютере не найден FFmpeg: укажите его папку в настройках.")
        return ffmpeg, ffprobe

    def _info(self, ffprobe: str, path: Path):
        key = (str(path), path.stat().st_mtime_ns)
        if key not in self._media:
            self._media = {key: probe(ffprobe, path)}
        return self._media[key]

    def _clip(self, clip_id: int):
        clip = self.database.get_clip(clip_id)
        if clip is None or not Path(clip["file_path"]).is_file():
            raise ValueError("Этого клипа уже нет на компьютере.")
        if reason := unavailable_reason(clip):
            raise ValueError(reason)
        return clip

    def _project(self, clip_id: int) -> tuple:
        """(клип, проект) в главном потоке: проект редактора или клип одним куском."""
        clip = self._clip(clip_id)
        start, length = clip["source_start"], clip["source_duration"]
        base = (round(start, 2), round(length, 2))
        path = timeline.project_path(self.database.path.parent, clip_id)
        saved = timeline.load_project(path, clip["source_path"], base) or {}
        current = self.settings.current
        preset = preset_from_json(clip["preset_json"],
                                  self.presets.get(clip["preset_name"] or ""))
        project = {
            "source": clip["source_path"], "base": list(base),
            "segments": ((round(start, 3), round(start + length, 3)),), "removed": (),
            "preset": preset, "layers": (), "main_muted": False, "pause": 1.5,
            "banner": bool(json.loads(clip["banner_info"] or "null")),
            "banner_moment": current.banner_moment / 100,
            "banner_seconds": float(current.banner_still_seconds),
        }
        try:
            if saved:
                segments = timeline.clean(saved["segments"], 0.0, 10 ** 7)
                if segments:
                    project["segments"] = segments
                    project["removed"] = timeline.clean(saved["removed"], 0.0, 10 ** 7)
                    project["layers"] = tracks.from_dicts(saved.get("layers"))
                project["preset"] = preset_from_json(json.dumps(saved["preset"]), preset)
                project.update(banner=bool(saved["banner"]), pause=float(saved["pause"]),
                               main_muted=bool(saved.get("main_muted", False)))
                for key in ("banner_moment", "banner_seconds"):
                    project[key] = float(saved.get(key, project[key]))
        except (KeyError, TypeError, ValueError) as error:
            log.warning("Проект монтажа повреждён: %s", error)
        return clip, project

    def open(self, clip_id: int) -> dict:
        clip, project = self.call(lambda: self._project(clip_id))
        _ffmpeg, ffprobe = self._tools()
        total = self._info(ffprobe, Path(clip["source_path"])).duration
        segments, preset = project["segments"], project["preset"]
        first, last = segments[0], segments[-1]
        return {
            "id": clip_id, "title": clip["title"],
            "length": round(timeline.length(segments), 2),
            # сдвиг начала: минус — раньше; конца: плюс — позже
            "start": [-round(min(first[0], MARGIN_SECONDS), 1),
                      round(max(first[1] - first[0] - MIN_PIECE, 0.0), 1)],
            "end": [-round(max(last[1] - last[0] - MIN_PIECE, 0.0), 1),
                    round(min(max(total - last[1], 0.0), MARGIN_SECONDS), 1)],
            "modes": MODES,
            "ranges": {name: RANGES[name] for name in SLIDERS},
            "values": {
                **{name: getattr(preset, name) for name in SLIDERS},
                "mode": preset.mode, "title": preset.title, "cam_on_top": preset.cam_on_top,
                "banner": project["banner"] and bool(self.settings.current.banner_path),
                "picture": bool(preset.cam_image) and Path(preset.cam_image).is_file(),
            },
            "has_banner": bool(self.settings.current.banner_path),
            "cuts": len(segments) - 1, "layers": len(project["layers"]),
        }

    # --- значения с телефона

    def _picture_folder(self) -> Path:
        return self.database.path.parent / "phone_images"

    def save_picture(self, data: bytes) -> str:
        """Картинка с телефона: проверяется и пересохраняется, имя берётся из содержимого."""
        image = QImage.fromData(data)
        if image.isNull() or image.width() * image.height() > MAX_PIXELS:
            raise ValueError("Это не картинка или она слишком большая.")
        if max(image.width(), image.height()) > MAX_PICTURE:
            image = image.scaled(MAX_PICTURE, MAX_PICTURE, Qt.AspectRatioMode.KeepAspectRatio,
                                 Qt.TransformationMode.SmoothTransformation)
        name = hashlib.sha256(data).hexdigest()[:24] + ".png"
        folder = self._picture_folder()
        folder.mkdir(parents=True, exist_ok=True)
        if not image.save(str(folder / name), "PNG"):
            raise ValueError("Не получилось сохранить картинку на компьютере.")
        return name

    def _edited(self, project: dict, values: dict) -> tuple:
        """(куски, вид кадра, баннер) с правками телефона; всё приводится к допустимому."""
        changes = {}
        for name in SLIDERS:
            if name in values:
                changes[name] = float(values[name])
        if values.get("mode") in MODES:
            changes["mode"] = values["mode"]
        if "title" in values:
            changes["title"] = str(values["title"])
        if "cam_on_top" in values:
            changes["cam_on_top"] = values["cam_on_top"] is True
        picture = values.get("picture_file")
        if picture:  # только имя, выданное save_picture: чужой путь не подставить
            path = self._picture_folder() / Path(str(picture)).name
            if not path.is_file():
                raise ValueError("Картинки на компьютере нет, выберите её ещё раз.")
            changes["cam_image"] = str(path)
        elif values.get("picture") is False:
            changes["cam_image"] = ""
        preset = replace(project["preset"], **changes).normalized()

        segments = [list(piece) for piece in project["segments"]]
        first, last = segments[0], segments[-1]
        first[0] = min(max(first[0] + float(values.get("start_shift", 0)), 0.0),
                       first[1] - MIN_PIECE)
        last[1] = max(last[1] + float(values.get("end_shift", 0)), last[0] + MIN_PIECE)
        banner = values.get("banner", project["banner"]) is True
        return (tuple((round(a, 3), round(b, 3)) for a, b in segments), preset,
                banner and bool(self.settings.current.banner_path))

    # --- кадр

    def _frame(self, ffmpeg: str, info, moment: float, banner=None):
        key = (str(info.path), round(moment, 1), banner is not None)
        with self._lock:
            if key in self._frames:
                return self._frames[key]
        image = image_from_rgb(*preview.grab_frame(
            ffmpeg, info, moment, FRAME_WIDTH if banner is None else 480, banner))
        with self._lock:
            self._frames[key] = image
            while len(self._frames) > 12:
                self._frames.popitem(last=False)
        return image

    def _banner_frame(self, ffmpeg: str, ffprobe: str):
        current = self.settings.current
        path = Path(current.banner_path)
        info = probe(ffprobe, path)
        banner = Banner(info, keying=keying_from_settings(current),
                        still_seconds=float(current.banner_still_seconds))
        image = self._frame(ffmpeg, info, info.duration / 2, banner)
        place = Placement(current.banner_width / 100, current.banner_height / 100,
                          current.banner_x / 100, current.banner_y / 100)
        return image, place

    def frame(self, clip_id: int, values: dict) -> bytes:
        """JPEG кадра 9:16 в выбранный момент клипа: теми же функциями, что и готовый файл."""
        _clip, project = self.call(lambda: self._project(clip_id))
        segments, preset, with_banner = self._edited(project, values)
        ffmpeg, ffprobe = self._tools()
        info = self._info(ffprobe, Path(project["source"]))
        length = timeline.length(segments)
        moment = min(max(float(values.get("moment", 0)), 0.0), max(length - 0.1, 0.0))
        left = moment
        for start, end in segments:
            if left < end - start:
                break
            left -= end - start
        source_time = min(start + left, max(info.duration - 0.1, 0.0))
        source = self._frame(ffmpeg, info, source_time)
        if preset.mode == "smart":
            spot = smart.resolve(preset, ffmpeg, info, source_time,
                                 min(6.0, max(info.duration - source_time, 1.0)),
                                 threading.Event())
            preset = replace(preset, mode="crop", x=spot.x)
        shown = preset
        start_at = preset.title_start
        if moment < start_at or (preset.title_seconds and moment >= start_at + preset.title_seconds):
            shown = replace(preset, title="")
        banner = place = None
        if with_banner:
            try:
                banner, place = self._banner_frame(ffmpeg, ffprobe)
            except (MediaError, OSError) as error:
                log.warning("Баннер для предпросмотра: %s", error)

        def draw():  # шрифты и картинки Qt — в главном потоке
            extra = [item for layer in project["layers"]
                     if layer.kind != "sound" and not layer.muted
                     and layer.start <= moment < layer.end
                     and (item := overlays.picture(layer))]
            return _jpeg(compose(source, shown, banner, place, extra))

        return self.call(draw)

    # --- сохранение

    def status(self) -> dict:
        return self.call(lambda: dict(self.job))

    def save(self, clip_id: int, values: dict, copy: bool) -> None:
        ffmpeg, ffprobe = self._tools()

        def start():
            if self.job["busy"]:
                raise ValueError("Уже сохраняется другой клип, дождитесь его.")
            if clip_id in self.page.editors:
                raise ValueError("Этот клип открыт в редакторе на компьютере: закройте его там.")
            clip, project = self._project(clip_id)
            segments, preset, with_banner = self._edited(project, values)
            self._start(ffmpeg, ffprobe, clip, project, segments, preset, with_banner, copy)

        self.call(start)

    def _start(self, ffmpeg, ffprobe, clip, project, segments, preset, with_banner, copy):
        current = self.settings.current
        original = Path(clip["file_path"])
        rendered = original.with_name(f"{original.stem}.edit-{time.time_ns()}.mp4")
        source = Path(project["source"])
        slots, cancel = self.page.render_slots, self._cancel
        cancel.clear()
        layers = project["layers"]

        def progress(share: float) -> None:
            self.job["percent"] = min(int(share * 100), 99)

        def job():
            info = probe(ffprobe, source)
            pieces = (*segments[:-1], (segments[-1][0], round(min(segments[-1][1], info.duration), 3)))
            banner = None
            if with_banner:
                banner = replace(banner_from_settings(current, ffprobe),
                                 moment=project["banner_moment"],
                                 still_seconds=project["banner_seconds"])

            def encode():
                export_clip(ffmpeg, ffprobe, info, pieces[0][0], timeline.length(pieces),
                            rendered, preset, current.encoder, cancel, progress, banner=banner,
                            segments=pieces, low_priority=True, layers=layers,
                            mute_main=project["main_muted"])

            try:
                if slots is None:
                    encode()
                else:
                    with slots:  # клипы с эфира и редакторы кодируют по очереди
                        encode()
            except Cancelled:
                return None
            duration = probe(ffprobe, rendered).duration
            thumbnail = None
            if current.library_root:
                thumbnail = make_thumbnail(ffmpeg, rendered, duration, current.library_root)
            return pieces, duration, thumbnail, banner.description() if banner else None

        def done(result):
            if result is None:
                self._finish("Сохранение прервано.")
                return
            try:
                self._store(clip["id"], rendered, project, preset, with_banner, copy, *result)
            except (OSError, ValueError) as error:
                rendered.unlink(missing_ok=True)
                self._finish(f"Не удалось записать файл: {error}")

        self.job.update(busy=True, percent=0, message="Сохраняю…", clip=clip["id"])
        self._task = workers.Task(job)
        self._task.signals.done.connect(done)
        self._task.signals.failed.connect(self._finish)
        workers.start(self._task)

    def _store(self, clip_id, rendered, project, preset, with_banner, copy,
               segments, duration, thumbnail, banner):
        clip = self.database.get_clip(clip_id)  # пока кодировали, клип могли убрать
        if clip is None or not Path(clip["file_path"]).is_file():
            raise ValueError("клип удалён или перемещён.")
        original = Path(clip["file_path"])
        target = original
        if copy:
            number = 1
            while (target := original.with_name(f"{original.stem}_edit{number}.mp4")).exists():
                number += 1
            os.rename(rendered, target)
            clip_id = self.database.copy_clip(
                str(original), str(target), duration, target.stat().st_size, banner, thumbnail)
        else:
            os.replace(rendered, original)
        start, length = segments[0][0], round(segments[-1][1] - segments[0][0], 2)
        self.database.update_render(
            clip_id, duration, target.stat().st_size, preset.name,
            json.dumps(asdict(preset), ensure_ascii=False), banner, thumbnail, start, length)
        saved = {**project, "segments": segments, "preset": asdict(preset),
                 "layers": tracks.to_dicts(project["layers"]), "banner": with_banner,
                 "base": [round(start, 2), length]}
        try:
            timeline.save_project(
                timeline.project_path(self.database.path.parent, clip_id), saved)
        except OSError as error:
            log.warning("Проект монтажа не сохранён: %s", error)
        self.page.refresh()
        self.job["done"] = clip_id
        self._finish(f"Готово: {target.name}")

    def _finish(self, message: str) -> None:
        self._task = None
        self.job.update(busy=False, percent=0, message=message)
