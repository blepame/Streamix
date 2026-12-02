"""Редактор одного клипа: кадр, веб-камера, масштаб и баннер из исходного фрагмента."""

import json
import logging
import os
import time
from dataclasses import asdict, fields
from pathlib import Path

from PySide6.QtWidgets import (
    QCheckBox, QDialog, QHBoxLayout, QPushButton, QScrollArea, QVBoxLayout,
)

from streamix.clips.banner import banner_from_settings
from streamix.clips.exporter import export_clip, make_thumbnail
from streamix.clips.presets import Preset, PresetManager
from streamix.core.database import Database
from streamix.core.environment import find_tool
from streamix.core.settings import SettingsManager
from streamix.media.probe import probe
from streamix.ui import workers
from streamix.ui.compose import Placement
from streamix.ui.frame_controls import FrameControls
from streamix.ui.pages.common import label
from streamix.ui.preview import Preview

log = logging.getLogger(__name__)


def preset_from_json(text: str | None, fallback: Preset) -> Preset:
    try:
        data = json.loads(text)
        known = {item.name for item in fields(Preset)}
        return Preset(**{k: v for k, v in data.items() if k in known}).normalized()
    except (TypeError, ValueError, AttributeError):
        return fallback


def unavailable_reason(clip) -> str:
    """Почему клип нельзя редактировать; пустая строка, если можно."""
    if not clip["source_path"]:
        return ("У этого клипа не сохранён исходный фрагмент: он создан до появления редактора "
                "или при выключенном хранении исходников.")
    if not Path(clip["source_path"]).is_file():
        return f"Исходный файл не найден, его переместили или удалили: {clip['source_path']}"
    return ""


class ClipEditor(QDialog):
    def __init__(self, settings: SettingsManager, database: Database, presets: PresetManager,
                 clip_id: int, parent=None):
        super().__init__(parent)
        self.settings, self.database = settings, database
        self.clip = database.get_clip(clip_id)
        self.result_path: Path | None = None
        self._task = None
        self.setWindowTitle(f"Редактор: {self.clip['title']}")
        self.resize(900, 780)

        layout = QHBoxLayout(self)
        left = QVBoxLayout()
        self.controls = FrameControls()
        self.controls.set_preset(preset_from_json(
            self.clip["preset_json"], presets.get(self.clip["preset_name"] or "")
        ))
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(self.controls)
        left.addWidget(scroll, 1)
        self.banner_box = QCheckBox("С баннером (настраивается в Presets → Баннер)")
        self.banner_box.setChecked(bool(json.loads(self.clip["banner_info"] or "null")))
        self.banner_box.setEnabled(bool(settings.current.banner_path))
        left.addWidget(self.banner_box)
        buttons = QHBoxLayout()
        self.save_button = QPushButton("Сохранить")
        self.save_button.setObjectName("primary")
        self.save_button.setToolTip("Заменяет файл этого клипа")
        self.save_button.clicked.connect(lambda: self.save(replace_original=True))
        self.copy_button = QPushButton("Сохранить как копию")
        self.copy_button.clicked.connect(lambda: self.save(replace_original=False))
        self.close_button = QPushButton("Закрыть")
        self.close_button.clicked.connect(self.reject)
        for button in (self.save_button, self.copy_button, self.close_button):
            buttons.addWidget(button)
        left.addLayout(buttons)
        self.status = label("Изменения действуют только на этот клип.", "muted")
        left.addWidget(self.status)
        layout.addLayout(left, 1)

        self.preview = Preview(settings)
        self.preview.choose_button.hide()  # источник у редактора один
        layout.addWidget(self.preview)
        self.controls.changed.connect(self.preview.set_preset)
        self.preview.source_changed.connect(self.controls.source.show_frame)
        self.banner_box.toggled.connect(self._apply_banner)
        self.preview.set_preset(self.controls.preset)
        self._apply_banner()
        self.preview.load(
            Path(self.clip["source_path"]),
            (self.clip["source_start"], self.clip["source_duration"]),
        )

    def _apply_banner(self, *_) -> None:
        current = self.settings.current
        self.preview.player.banner_volume = current.banner_volume / 100
        self.preview.set_banner(
            current.banner_path if self.banner_box.isChecked() else "",
            Placement(current.banner_width / 100, current.banner_height / 100,
                      current.banner_x / 100, current.banner_y / 100),
            current.banner_moment / 100,
        )

    def _busy(self, busy: bool) -> None:
        for button in (self.save_button, self.copy_button, self.close_button):
            button.setEnabled(not busy)

    def save(self, replace_original: bool) -> None:
        if self._task:
            return
        current = self.settings.current
        ffmpeg = find_tool("ffmpeg", current.ffmpeg_dir)
        ffprobe = find_tool("ffprobe", current.ffmpeg_dir)
        if not ffmpeg or not ffprobe:
            self.status.setText("FFmpeg не найден. Укажите его папку в настройках.")
            return
        self.preview.stop()
        clip, preset = self.clip, self.controls.preset
        with_banner = self.banner_box.isChecked()
        original = Path(clip["file_path"])
        rendered = original.with_name(f"{original.stem}.edit-{time.time_ns()}.mp4")

        def job():
            info = probe(ffprobe, Path(clip["source_path"]))
            banner = banner_from_settings(current, ffprobe) if with_banner else None
            export_clip(ffmpeg, ffprobe, info, clip["source_start"], clip["source_duration"],
                        rendered, preset, current.encoder, banner=banner)
            duration = probe(ffprobe, rendered).duration
            thumbnail = None
            if current.library_root:
                thumbnail = make_thumbnail(ffmpeg, rendered, duration, current.library_root)
            return duration, thumbnail, banner.description() if banner else None

        self.status.setText("Сохраняю…")
        self._busy(True)
        self._task = workers.Task(job)
        self._task.signals.done.connect(
            lambda result: self._rendered(rendered, replace_original, preset, *result)
        )
        self._task.signals.failed.connect(self._failed)
        workers.start(self._task)

    def _rendered(self, rendered: Path, replace_original: bool, preset: Preset,
                  duration: float, thumbnail: str | None, banner: dict | None) -> None:
        original = Path(self.clip["file_path"])
        target = original
        try:
            if replace_original:
                os.replace(rendered, original)
            else:
                number = 1
                while (target := original.with_name(f"{original.stem}_edit{number}.mp4")).exists():
                    number += 1
                os.rename(rendered, target)
        except OSError as error:
            rendered.unlink(missing_ok=True)
            self._failed(f"Не удалось записать файл, возможно, он открыт: {error}")
            return
        clip_id = self.clip["id"]
        if not replace_original:
            clip_id = self.database.copy_clip(
                str(original), str(target), duration, target.stat().st_size, banner, thumbnail
            )
        self.database.update_render(
            clip_id, duration, target.stat().st_size, preset.name,
            json.dumps(asdict(preset), ensure_ascii=False), banner, thumbnail,
        )
        self.clip = self.database.get_clip(self.clip["id"])
        self.result_path = target
        self._task = None
        self._busy(False)
        self.status.setText(f"Готово: {target.name}")

    def _failed(self, message: str) -> None:
        self._task = None
        self._busy(False)
        self.status.setText(message)

    def reject(self) -> None:
        if self._task:  # крестик и Esc не прерывают запись на середине
            return
        self.preview.save_volume()
        self.preview.stop()
        super().reject()
