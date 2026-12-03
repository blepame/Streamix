"""Пресеты кадра 9:16 и баннер с общим предпросмотром."""

import logging
from dataclasses import replace
from pathlib import Path

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QFileDialog, QFormLayout, QHBoxLayout, QInputDialog,
    QPushButton, QSlider, QTabWidget, QVBoxLayout, QWidget,
)

from streamix.clips.presets import BUILTIN_NAMES, Preset, PresetManager
from streamix.core.settings import LIMITS, SettingsManager
from streamix.ui.compose import Placement
from streamix.ui.frame_controls import FrameControls
from streamix.ui.pages.common import Page, card, label
from streamix.ui.preview import Preview

log = logging.getLogger(__name__)

BANNER_SLIDERS = (
    ("banner_width", "Ширина, %"),
    ("banner_height", "Высота, %"),
    ("banner_x", "Положение по горизонтали"),
    ("banner_y", "Положение по вертикали"),
    ("banner_volume", "Громкость, %"),
    ("banner_moment", "Момент появления, % клипа"),
)

class PresetsPage(Page):
    changed = Signal()  # изменился список или выбранный пресет

    def __init__(self, settings: SettingsManager, manager: PresetManager):
        super().__init__("Пресеты")
        self.settings = settings
        self.manager = manager
        self.current = manager.get(settings.current.preset)
        self._loading = False  # заполнение полей баннера

        columns = QHBoxLayout()
        self.body.addLayout(columns)
        frame, outer = card()
        columns.addWidget(frame, 1)
        tabs = QTabWidget()
        outer.addWidget(tabs)
        frame_tab = QWidget()
        left = QVBoxLayout(frame_tab)
        tabs.addTab(frame_tab, "Кадр")
        tabs.addTab(self._banner_tab(), "Баннер")

        row = QHBoxLayout()
        self.names = QComboBox()
        self.names.currentTextChanged.connect(self._select)
        row.addWidget(self.names, 1)
        new = QPushButton("Новый…")
        new.clicked.connect(self._new)
        self.delete = QPushButton()
        self.delete.clicked.connect(self._remove)
        row.addWidget(new)
        row.addWidget(self.delete)
        left.addLayout(row)
        left.addWidget(label(
            "Выбранный здесь пресет применяется ко всем новым клипам. "
            "Изменения сохраняются кнопкой «Сохранить».", "muted"
        ))

        self.controls = FrameControls()
        self.controls.changed.connect(self._edited)
        self.sliders = self.controls.sliders
        left.addWidget(self.controls)

        save_row = QHBoxLayout()
        save = QPushButton("Сохранить")
        save.setObjectName("primary")
        save.clicked.connect(self._save)
        save_row.addWidget(save)
        self.status = label("", "muted")
        save_row.addWidget(self.status, 1)
        left.addLayout(save_row)
        left.addStretch()

        right = QVBoxLayout()
        columns.addLayout(right)
        self.preview = Preview(settings)
        self.preview.source_changed.connect(self.controls.source.show_frame)
        right.addWidget(self.preview)
        self.body.addStretch()
        self._load_banner()
        self._fill_names(self.current.name)

    # --- баннер

    def _banner_tab(self) -> QWidget:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.addWidget(label(
            "Основное видео останавливается и остаётся видно, поверх проигрывается баннер, "
            "затем видео продолжается. Настройки баннера сохраняются сразу и общие для всех пресетов.",
            "muted",
        ))
        row = QHBoxLayout()
        choose = QPushButton("Выбрать баннер…")
        choose.setObjectName("primary")
        choose.clicked.connect(self._choose_banner)
        row.addWidget(choose)
        self.banner_remove = QPushButton("Убрать баннер")
        self.banner_remove.clicked.connect(lambda: self.set_banner_file(""))
        row.addWidget(self.banner_remove)
        row.addStretch()
        layout.addLayout(row)
        self.banner_name = label("", "muted")
        layout.addWidget(self.banner_name)
        self.banner_enabled = QCheckBox("Вставлять во все новые клипы")
        self.banner_enabled.toggled.connect(self._banner_edited)
        layout.addWidget(self.banner_enabled)
        form = QFormLayout()
        layout.addLayout(form)
        self.banner_sliders = {}
        for name, title in BANNER_SLIDERS:
            slider = QSlider(Qt.Orientation.Horizontal)
            slider.setRange(*LIMITS[name])
            slider.valueChanged.connect(self._banner_edited)
            self.banner_sliders[name] = slider
            form.addRow(title, slider)
        layout.addWidget(label(
            "Отдельный клип можно изменить в «Списке клипов» кнопкой «Редактировать».", "muted"
        ))
        layout.addStretch()
        self._banner_path = ""
        # Запись на диск после паузы, чтобы не сохранять на каждом шаге ползунка.
        self._banner_timer = QTimer(self)
        self._banner_timer.setSingleShot(True)
        self._banner_timer.setInterval(300)
        self._banner_timer.timeout.connect(self.save_banner)
        return tab

    def _load_banner(self) -> None:
        current = self.settings.current
        self._loading = True
        self._banner_path = current.banner_path
        self.banner_enabled.setChecked(current.banner_enabled)
        for name, slider in self.banner_sliders.items():
            slider.setValue(getattr(current, name))
        self._loading = False
        self._show_banner()

    def _choose_banner(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Баннер", "", "Видео MP4 (*.mp4);;Все файлы (*)"
        )
        if path:
            self.set_banner_file(path)

    def set_banner_file(self, path: str) -> None:
        self._banner_path = path
        self._loading = True
        self.banner_enabled.setChecked(bool(path))
        self._loading = False
        self._show_banner()
        self.save_banner()

    def _banner_edited(self, *_) -> None:
        if self._loading:
            return
        self._show_banner()
        self._banner_timer.start()

    def _show_banner(self) -> None:
        has_file = bool(self._banner_path)
        self.banner_name.setText(
            Path(self._banner_path).name if has_file else "Баннер не выбран."
        )
        self.banner_name.setToolTip(self._banner_path)
        self.banner_remove.setEnabled(has_file)
        self.banner_enabled.setEnabled(has_file)
        if hasattr(self, "preview"):
            self._apply_banner()

    def _apply_banner(self) -> None:
        value = {name: slider.value() / 100 for name, slider in self.banner_sliders.items()}
        self.preview.player.banner_volume = value["banner_volume"]
        self.preview.set_banner(
            self._banner_path,
            Placement(value["banner_width"], value["banner_height"],
                      value["banner_x"], value["banner_y"]),
            value["banner_moment"],
        )

    def save_banner(self) -> None:
        self._banner_timer.stop()
        try:
            self.settings.update(
                banner_path=self._banner_path,
                banner_enabled=self.banner_enabled.isChecked() and bool(self._banner_path),
                **{name: slider.value() for name, slider in self.banner_sliders.items()},
            )
        except OSError as error:
            log.exception("Не удалось сохранить настройки баннера")
            self.banner_name.setText(f"Не удалось сохранить: {error}")

    # --- пресеты

    def _fill_names(self, chosen: str) -> None:
        self.names.blockSignals(True)
        self.names.clear()
        self.names.addItems(self.manager.names())
        self.names.setCurrentText(chosen)
        self.names.blockSignals(False)
        self._select(self.names.currentText())

    def _select(self, name: str) -> None:
        self.current = self.manager.get(name)
        self._load()
        if self.settings.current.preset != self.current.name:
            try:
                self.settings.update(preset=self.current.name)
            except OSError:
                log.exception("Не удалось запомнить выбранный пресет")
        self.status.setText("")
        self.changed.emit()

    def _load(self) -> None:
        self.controls.set_preset(self.current)
        self.delete.setText("Сбросить" if self.current.name in BUILTIN_NAMES else "Удалить")
        self.preview.set_preset(self.current)

    def _edited(self, preset: Preset) -> None:
        self.current = preset
        self.status.setText("Есть несохранённые изменения.")
        self.preview.set_preset(preset)

    def _save(self) -> None:
        try:
            self.current = self.manager.save(self.current)
        except OSError as error:
            self.status.setText(f"Не удалось сохранить: {error}")
            return
        self.status.setText("Пресет сохранён.")
        self.changed.emit()

    def create(self, name: str) -> bool:
        """Новый пресет на основе открытого."""
        name = name.strip()[:60]
        if not name or name in self.manager.names():
            self.status.setText("Нужно новое, ещё не занятое имя.")
            return False
        self.manager.save(replace(self.current, name=name))
        self._fill_names(name)
        return True

    def _new(self) -> None:
        name, accepted = QInputDialog.getText(self, "Новый пресет", "Название:")
        if accepted:
            self.create(name)

    def _remove(self) -> None:
        name = self.current.name
        self.manager.remove(name)
        self._fill_names(name if name in BUILTIN_NAMES else self.manager.names()[0])

    def refresh(self) -> None:
        self._apply_banner()
        self.preview.redraw()

    def shutdown(self) -> None:
        if self._banner_timer.isActive():
            self.save_banner()
        self.preview.save_volume()
        self.preview.stop()
