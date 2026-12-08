"""Пресеты кадра 9:16 и баннер с общим предпросмотром."""

import logging
from dataclasses import replace
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QColor, QImage
from PySide6.QtWidgets import (
    QCheckBox, QColorDialog, QComboBox, QFileDialog, QFormLayout, QHBoxLayout, QInputDialog, QLineEdit,
    QListWidget, QListWidgetItem, QPushButton, QSlider, QTabWidget, QVBoxLayout, QWidget,
)

from streamix.clips.banner import FILE_FILTER, Keying
from streamix.clips.frames import frames, streamers
from streamix.clips.presets import (
    BUILTIN_NAMES, Preset, PresetManager, bindings, pack_bindings, streamer_key,
)
from streamix.core.settings import LIMITS, SettingsManager
from streamix.ui.compose import Placement
from streamix.ui.frame_controls import FrameControls
from streamix.ui.pages.common import EmptyHint, Page, card, label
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
KEY_SLIDERS = (
    ("banner_key_similarity", "Сила удаления фона, %"),
    ("banner_key_blend", "Мягкость края, %"),
)
STILL_SLIDER = ("banner_still_seconds", "Картинка видна, с")

SAMPLE_TEXT = "Показан образец кадра. Выберите видео, чтобы увидеть настоящий."


class PresetsPage(Page):
    changed = Signal()  # изменился список или выбранный пресет

    def __init__(self, settings: SettingsManager, manager: PresetManager):
        super().__init__("Пресеты")
        self.settings = settings
        self.manager = manager
        self.current = manager.get(settings.current.preset)
        self._loading = False  # заполнение полей баннера
        self.data_root = settings.path.parent  # главное окно задаёт папку данных
        self.streamer = ""       # для кого настраивается кадр; пусто — общий пресет
        self._frame = 0          # какой из сохранённых кадров показан
        self._still = False      # в предпросмотре кадр стримера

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
        tabs.addTab(self._streamers_tab(), "Стримеры")

        row = QHBoxLayout()
        row.addWidget(label("Стример"))
        self.who = QComboBox()
        self.who.currentIndexChanged.connect(self._who_changed)
        row.addWidget(self.who, 1)
        self.other_frame = QPushButton("Другой кадр")
        self.other_frame.setToolTip("Перелистать последние сохранённые кадры эфира")
        self.other_frame.clicked.connect(self._next_frame)
        row.addWidget(self.other_frame)
        left.addLayout(row)
        row = QHBoxLayout()
        row.addWidget(label("Пресет"))
        self.names = QComboBox()
        self.names.currentTextChanged.connect(self._chosen)
        row.addWidget(self.names, 1)
        new = QPushButton("Новый…")
        new.clicked.connect(self._new)
        self.delete = QPushButton()
        self.delete.clicked.connect(self._remove)
        row.addWidget(new)
        row.addWidget(self.delete)
        left.addLayout(row)
        # Кнопка сразу под пресетом: под настройками она уезжала за край окна.
        save_row = QHBoxLayout()
        save = QPushButton("Сохранить")
        save.setObjectName("primary")
        save.clicked.connect(self._save)
        save_row.addWidget(save)
        self.status = label("", "muted")
        save_row.addWidget(self.status, 1)
        left.addLayout(save_row)
        self.hint = label("", "muted")
        left.addWidget(self.hint)
        self._show_hint()

        self.controls = FrameControls()
        self.controls.set_clip_length(settings.current.clip_max_seconds)
        self.controls.changed.connect(self._edited)
        self.sliders = self.controls.sliders
        left.addWidget(self.controls)

        left.addStretch()

        right = QVBoxLayout()
        columns.addLayout(right)
        self.preview = Preview(settings)
        self.preview.source_changed.connect(self.controls.source.show_frame)
        self.preview.banner_loaded.connect(self._banner_loaded)
        right.addWidget(self.preview)
        self.body.addStretch()
        self._load_banner()
        self._fill_names(self.current.name)
        self._fill_streamers()

    # --- свой пресет у стримера

    def _streamers_tab(self) -> QWidget:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.addWidget(label(
            "Веб-камера у каждого стримера стоит по-своему. Проще всего на вкладке «Кадр» "
            "выбрать стримера, обвести камеру и нажать «Сохранить». Здесь можно привязать "
            "готовый пресет по нику. У остальных действует общий пресет.",
            "muted",
        ))
        self.per_streamer = QCheckBox("Свой пресет для каждого стримера")
        self.per_streamer.setChecked(self.settings.current.per_streamer_preset)
        self.per_streamer.toggled.connect(self._toggle_streamers)
        layout.addWidget(self.per_streamer)
        row = QHBoxLayout()
        self.nick = QLineEdit()
        self.nick.setPlaceholderText("Ник или ссылка на канал")
        self.nick.returnPressed.connect(self.bind)
        row.addWidget(self.nick, 1)
        self.bound_preset = QComboBox()
        row.addWidget(self.bound_preset, 1)
        add = QPushButton("Привязать")
        add.setObjectName("primary")
        add.clicked.connect(self.bind)
        row.addWidget(add)
        layout.addLayout(row)
        self.bound_list = QListWidget()
        EmptyHint(self.bound_list, "Пока никто не привязан: введите ник выше и нажмите «Привязать».")
        layout.addWidget(self.bound_list)
        row = QHBoxLayout()
        unbind = QPushButton("Убрать привязку")
        unbind.clicked.connect(self.unbind)
        row.addWidget(unbind)
        self.bind_status = label("", "muted")
        row.addWidget(self.bind_status, 1)
        layout.addLayout(row)
        layout.addWidget(label(
            "Для видеофайлов ником считается поле «Стример (имя папки)». "
            "Уже созданные клипы не меняются.", "muted"
        ))
        self._show_bindings()
        return tab

    def _show_hint(self) -> None:
        if self.streamer:
            current = self.settings.current
            own = bindings(current).get(self.streamer)
            if own and current.per_streamer_preset:
                text = f"Для клипов {self.streamer} используется пресет «{own}»."
            else:
                text = f"У {self.streamer} пока общий пресет."
            self.hint.setText(
                text + " Выбор пресета сразу назначает его стримеру. Чтобы указать камеру, "
                "нужен вид «Игра и веб-камера»; после этого нажмите «Сохранить»."
            )
            return
        if self.settings.current.per_streamer_preset:
            text = (
                "Здесь пресет только настраивается. Общий пресет выбирается на странице анализа, "
                "пресеты стримеров — на вкладке «Стримеры»."
            )
        else:
            text = "Выбранный здесь пресет применяется ко всем новым клипам."
        self.hint.setText(text + " Изменения сохраняются кнопкой «Сохранить».")

    def _show_bindings(self) -> None:
        self.bound_list.clear()
        for nick, name in sorted(bindings(self.settings.current).items()):
            item = QListWidgetItem(f"{nick} — {name}")
            item.setData(Qt.ItemDataRole.UserRole, nick)
            self.bound_list.addItem(item)
        if hasattr(self, "who") and hasattr(self, "preview"):
            self._fill_streamers()

    # --- настройка кадра конкретного стримера

    def _fill_streamers(self) -> None:
        nicks = sorted({*streamers(self.data_root), *bindings(self.settings.current)})
        if self.streamer:
            nicks = sorted({*nicks, self.streamer})
        self.who.blockSignals(True)
        self.who.clear()
        self.who.addItem("Все (общий пресет)", "")
        for nick in nicks:
            self.who.addItem(nick, nick)
        self.who.setCurrentIndex(max(self.who.findData(self.streamer), 0))
        self.who.blockSignals(False)
        if not self.preview.has_video:  # выбранное пользователем видео не заменяется
            self._show_frame()

    def _who_changed(self, *_) -> None:
        self.streamer = self.who.currentData() or ""
        self._frame = 0
        current = self.settings.current
        name = bindings(current).get(self.streamer) if self.streamer else None
        if name not in self.manager.names():
            name = current.preset
        self._fill_names(self.manager.get(name).name)
        self._show_hint()
        self._show_frame()

    def set_data_root(self, root: Path) -> None:
        self.data_root = root
        self._fill_streamers()

    def _next_frame(self) -> None:
        self._frame += 1
        self._show_frame()

    def _show_frame(self) -> None:
        saved = frames(self.data_root, self.streamer) if self.streamer else []
        self.other_frame.setVisible(len(saved) > 1)
        if saved:
            self._frame %= len(saved)
            path = saved[self._frame]
            image = QImage(str(path))
            if not image.isNull():
                taken = datetime.fromtimestamp(path.stat().st_mtime).strftime("%d.%m %H:%M")
                self.preview.show_still(
                    image, f"Кадр эфира {self.streamer} от {taken} ({self._frame + 1} из {len(saved)})"
                )
                self._still = True
                return
        if self._still and not self.preview.has_video:
            self._still = False
            self.preview.show_still(None, SAMPLE_TEXT)
        if self.streamer:
            self.preview.message.setText(
                f"Кадра {self.streamer} ещё нет: он сохранится сам во время анализа эфира."
            )
        elif not self.preview.has_video:
            self.preview.message.setText(SAMPLE_TEXT)

    def _assign(self, name: str) -> bool:
        value = bindings(self.settings.current)
        value[self.streamer] = name
        if not self._update_settings(
            streamer_presets=pack_bindings(value), per_streamer_preset=True
        ):
            return False
        self.per_streamer.setChecked(True)
        self._show_bindings()
        return True

    def _chosen(self, name: str) -> None:
        """Пользователь выбрал пресет в списке."""
        assigned = bool(self.streamer) and self._assign(name)
        self._select(name)
        if self.streamer:
            self._show_hint()
        if assigned:
            self.status.setText(f"Назначено стримеру {self.streamer}.")

    def _toggle_streamers(self, enabled: bool) -> None:
        if not self._update_settings(per_streamer_preset=enabled):
            return
        self._show_hint()
        if not enabled:  # открытый пресет снова должен совпадать с общим
            self._fill_names(self.settings.current.preset)

    def _update_settings(self, **changes) -> bool:
        try:
            self.settings.update(**changes)
        except OSError as error:
            log.exception("Не удалось сохранить привязки пресетов")
            self.bind_status.setText(f"Не удалось сохранить: {error}")
            return False
        return True

    def bind(self) -> None:
        nick = streamer_key(self.nick.text())
        if not nick:
            self.bind_status.setText("Введите ник стримера.")
            return
        value = bindings(self.settings.current)
        value[nick] = self.bound_preset.currentText()
        if not self._update_settings(streamer_presets=pack_bindings(value)):
            return
        self.nick.clear()
        self._show_bindings()
        self.per_streamer.setChecked(True)  # привязали — значит, хотят пользоваться
        self.bind_status.setText(f"Привязано: {nick}.")

    def unbind(self) -> None:
        item = self.bound_list.currentItem()
        if item is None:
            self.bind_status.setText("Выберите стримера в списке.")
            return
        value = bindings(self.settings.current)
        value.pop(item.data(Qt.ItemDataRole.UserRole), None)
        if self._update_settings(streamer_presets=pack_bindings(value)):
            self._show_bindings()
            self.bind_status.setText("Привязка убрана.")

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
        self.still_slider = QSlider(Qt.Orientation.Horizontal)
        self.still_slider.setRange(*LIMITS[STILL_SLIDER[0]])
        self.still_slider.valueChanged.connect(self._banner_edited)
        self.still_label = label(STILL_SLIDER[1])
        form.addRow(self.still_label, self.still_slider)

        # Однотонный фон (green screen). У файла с прозрачностью ключ не нужен.
        self.banner_key = QCheckBox("Убрать однотонный фон (green screen)")
        self.banner_key.toggled.connect(self._key_toggled)
        self.banner_key.toggled.connect(self._banner_edited)
        layout.addWidget(self.banner_key)
        key_row = QHBoxLayout()
        self.key_color_button = QPushButton()
        self.key_color_button.setToolTip("Цвет, который станет прозрачным")
        self.key_color_button.clicked.connect(self._choose_key_color)
        key_row.addWidget(self.key_color_button)
        self.key_pick_button = QPushButton("Взять цвет из угла баннера")
        self.key_pick_button.clicked.connect(self._pick_key_color)
        key_row.addWidget(self.key_pick_button)
        key_row.addStretch()
        layout.addLayout(key_row)
        key_form = QFormLayout()
        layout.addLayout(key_form)
        self.key_sliders = {}
        for name, title in KEY_SLIDERS:
            slider = QSlider(Qt.Orientation.Horizontal)
            slider.setRange(*LIMITS[name])
            slider.valueChanged.connect(self._banner_edited)
            self.key_sliders[name] = slider
            key_form.addRow(title, slider)
        self.banner_key_hint = label("", "muted")
        self.banner_key_hint.setWordWrap(True)
        layout.addWidget(self.banner_key_hint)
        self._key_color = "#00ff00"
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
        for name, slider in self.key_sliders.items():
            slider.setValue(getattr(current, name))
        self.still_slider.setValue(current.banner_still_seconds)
        self.banner_key.setChecked(current.banner_key)
        self._key_color = current.banner_key_color
        self._loading = False
        self._show_banner()

    def _choose_banner(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Баннер", "", FILE_FILTER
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
        self._show_key()
        if hasattr(self, "preview"):
            self._apply_banner()

    def _keying(self) -> Keying:
        if not self.banner_key.isChecked():
            return Keying()
        return Keying(self._key_color, self.key_sliders["banner_key_similarity"].value() / 100,
                      self.key_sliders["banner_key_blend"].value() / 100)

    def _show_key(self) -> None:
        """Состояние элементов ключа и подсказка по прочитанному файлу."""
        self.key_color_button.setText(f"Цвет фона: {self._key_color}")
        self.key_color_button.setStyleSheet(
            f"QPushButton {{ border-left: 18px solid {self._key_color}; }}")
        banner = getattr(getattr(self, "preview", None), "banner", None)
        transparent = banner is not None and banner.info.alpha
        on = self.banner_key.isChecked() and not transparent
        self.banner_key.setEnabled(bool(self._banner_path) and not transparent)
        for widget in (self.key_color_button, *self.key_sliders.values()):
            widget.setEnabled(on)
        corner = getattr(getattr(self, "preview", None), "banner_corner", "")
        self.key_pick_button.setEnabled(on and bool(corner))
        still = banner is not None and banner.still
        self.still_slider.setVisible(still)
        self.still_label.setVisible(still)
        if banner is None:
            text = ""
        elif transparent:
            text = "У файла уже прозрачный фон: удалять ничего не нужно."
        elif not self.banner_key.isChecked() and corner and Keying(corner).despill():
            text = (f"Похоже, фон баннера однотонный ({corner}). "
                    "Включите «Убрать однотонный фон», чтобы он стал прозрачным.")
        elif self.banner_key.isChecked():
            text = ("Если остаются пятна фона, увеличьте силу удаления; "
                    "если пропадают края картинки, уменьшите её.")
        else:
            text = ""
        self.banner_key_hint.setText(text)
        self.banner_key_hint.setVisible(bool(text))

    def _banner_loaded(self, _banner) -> None:
        self._show_key()

    def _key_toggled(self, on: bool) -> None:
        """При включении ключа цвет сразу берётся с фона баннера, если он однотонный."""
        corner = self.preview.banner_corner
        if on and not self._loading and corner and Keying(corner).despill():
            self._key_color = corner

    def _choose_key_color(self) -> None:
        color = QColorDialog.getColor(QColor(self._key_color), self, "Цвет фона баннера")
        if color.isValid():
            self._set_key_color(color.name())

    def _pick_key_color(self) -> None:
        if self.preview.banner_corner:
            self._set_key_color(self.preview.banner_corner)

    def _set_key_color(self, color: str) -> None:
        self._key_color = color.lower()
        self._banner_edited()

    def _apply_banner(self) -> None:
        value = {name: slider.value() / 100 for name, slider in self.banner_sliders.items()}
        self.preview.player.banner_volume = value["banner_volume"]
        self.preview.set_banner(
            self._banner_path,
            Placement(value["banner_width"], value["banner_height"],
                      value["banner_x"], value["banner_y"]),
            value["banner_moment"],
            self._keying(), float(self.still_slider.value()),
        )

    def save_banner(self) -> None:
        self._banner_timer.stop()
        try:
            self.settings.update(
                banner_path=self._banner_path,
                banner_enabled=self.banner_enabled.isChecked() and bool(self._banner_path),
                banner_key=self.banner_key.isChecked(),
                banner_key_color=self._key_color,
                banner_still_seconds=self.still_slider.value(),
                **{name: slider.value() for name, slider in self.banner_sliders.items()},
                **{name: slider.value() for name, slider in self.key_sliders.items()},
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
        chosen_bound = self.bound_preset.currentText()
        self.bound_preset.clear()
        self.bound_preset.addItems(self.manager.names())
        self.bound_preset.setCurrentText(chosen_bound or chosen)
        self._select(self.names.currentText())

    def _select(self, name: str) -> None:
        self.current = self.manager.get(name)
        self._load()
        # Со своими пресетами у стримеров открыть пресет для настройки — не значит сделать общим.
        current = self.settings.current
        if (not self.streamer and not current.per_streamer_preset
                and current.preset != self.current.name):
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
        preset = self.current
        if self.streamer and preset.name != self.streamer:
            # Общим пресетом пользуются и другие: камера стримера не должна менять их клипы.
            current = self.settings.current
            others = {n for nick, n in bindings(current).items() if nick != self.streamer}
            if preset.name in BUILTIN_NAMES | others | {current.preset}:
                preset = replace(preset, name=self.streamer[:60])
        try:
            self.current = self.manager.save(preset)
        except OSError as error:
            self.status.setText(f"Не удалось сохранить: {error}")
            return
        if self.streamer:
            name = self.current.name
            if not self._assign(name):
                return
            self._fill_names(name)
            self._show_hint()
            self.status.setText(f"Сохранено: пресет «{name}» у стримера {self.streamer}.")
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
        if name not in BUILTIN_NAMES:
            value = bindings(self.settings.current)
            kept = {nick: preset for nick, preset in value.items() if preset != name}
            changes = {}
            if kept != value:
                changes["streamer_presets"] = pack_bindings(kept)
            if self.settings.current.preset == name:
                changes["preset"] = self.manager.names()[0]
            if changes and self._update_settings(**changes):
                self._show_bindings()
        self._fill_names(name if name in BUILTIN_NAMES else self.manager.names()[0])

    def refresh(self) -> None:
        self.controls.set_clip_length(self.settings.current.clip_max_seconds)
        self._fill_streamers()
        self._apply_banner()
        self.preview.redraw()

    def shutdown(self) -> None:
        if self._banner_timer.isActive():
            self.save_banner()
        self.preview.save_volume()
        self.preview.stop()
