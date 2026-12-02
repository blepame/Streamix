import logging
from pathlib import Path

from PySide6.QtWidgets import (
    QApplication,
    QCheckBox, QComboBox, QFileDialog, QFormLayout, QHBoxLayout, QLineEdit, QPushButton, QSpinBox,
)

from streamix.core.constants import LISTS_DIR_NAME
from streamix.core.database import Database
from streamix.core.settings import LIMITS, SettingsManager
from streamix.ui import animations
from streamix.ui.cleanup_panel import CleanupPanel
from streamix.ui.pages.common import Page, card, label
from streamix.ui.theme import DEFAULT_THEME, THEMES, apply_theme

log = logging.getLogger(__name__)

ENCODER_LABELS = (
    ("auto", "Авто (NVENC, если доступен)"),
    ("nvenc", "Только NVIDIA NVENC"),
    ("software", "Программное (процессор)"),
)

NUMBER_FIELDS = (
    ("interest_threshold", "Порог интересности", ""),
    ("clip_min_seconds", "Минимальная длина клипа", " с"),
    ("clip_max_seconds", "Максимальная длина клипа", " с"),
    ("pre_roll_seconds", "Контекст до события", " с"),
    ("post_roll_seconds", "Контекст после события", " с"),
)


class SettingsPage(Page):
    def __init__(self, settings: SettingsManager, database: Database, is_busy):
        super().__init__("Настройки")
        self.settings = settings

        look, look_layout = card()
        look_form = QFormLayout()
        look_layout.addLayout(look_form)
        self.theme_box = QComboBox()
        for key, theme in THEMES.items():
            self.theme_box.addItem(theme.title, key)
        current = settings.current.theme
        self.theme_box.setCurrentIndex(
            self.theme_box.findData(current if current in THEMES else DEFAULT_THEME)
        )
        self.theme_box.currentIndexChanged.connect(self._change_theme)
        look_form.addRow("Тема", self.theme_box)
        self.performance_box = QCheckBox("Отключить все анимации (для слабых компьютеров)")
        self.performance_box.setChecked(settings.current.performance_mode)
        self.performance_box.toggled.connect(self._change_performance)
        look_form.addRow("Производительный режим", self.performance_box)
        self.body.addWidget(look)

        frame, layout = card()
        form = QFormLayout()
        form.setSpacing(10)
        layout.addLayout(form)

        self.library_edit = self._folder_row(form, "Папка сохранения")
        self.numbers = {}
        for key, title, suffix in NUMBER_FIELDS:
            box = QSpinBox()
            box.setRange(*LIMITS[key])
            box.setSuffix(suffix)
            self.numbers[key] = box
            form.addRow(title, box)
        self.encoder_box = QComboBox()
        for value, title in ENCODER_LABELS:
            self.encoder_box.addItem(title, value)
        form.addRow("Кодирование видео", self.encoder_box)
        self.ffmpeg_edit = self._folder_row(form, "Папка FFmpeg (пусто — найти самому)")
        self.keep_sources = QCheckBox("Хранить исходники клипов с эфира (для редактора)")
        self.keep_sources.setToolTip("Примерно 20–40 МБ на клип в папке .sources")
        form.addRow("Редактор клипов", self.keep_sources)
        self.require_evidence = QCheckBox("Только при смехе, крике или реакции чата")
        self.require_evidence.setToolTip(
            "Без галочки клипом станет и просто громкий момент: клипов больше, но случайных тоже."
        )
        form.addRow("Отбор клипов", self.require_evidence)
        self.body.addWidget(frame)

        row = QHBoxLayout()
        save = QPushButton("Сохранить")
        save.setObjectName("primary")
        save.clicked.connect(self.save)
        row.addWidget(save)
        self.status = label("", "muted")
        row.addWidget(self.status, 1)
        self.body.addLayout(row)
        self.cleanup = CleanupPanel(settings, database, is_busy, self)
        self.body.addWidget(self.cleanup.frame)
        self.body.addStretch()
        self.load()

    def _change_performance(self, on: bool) -> None:
        """Действует и запоминается сразу."""
        animations.set_enabled(not on)
        try:
            self.settings.update(performance_mode=on)
        except OSError:
            log.exception("Не удалось запомнить производительный режим")

    def _change_theme(self, *_) -> None:
        """Тема применяется и запоминается сразу, без кнопки «Сохранить»."""
        name = self.theme_box.currentData()
        apply_theme(QApplication.instance(), name)
        try:
            self.settings.update(theme=name)
        except OSError:
            log.exception("Не удалось запомнить тему")

    def _folder_row(self, form: QFormLayout, title: str) -> QLineEdit:
        row = QHBoxLayout()
        edit = QLineEdit()
        button = QPushButton("Обзор…")

        def browse():
            folder = QFileDialog.getExistingDirectory(self, title, edit.text())
            if folder:
                edit.setText(str(Path(folder)))

        button.clicked.connect(browse)
        row.addWidget(edit, 1)
        row.addWidget(button)
        form.addRow(title, row)
        return edit

    def load(self) -> None:
        current = self.settings.current
        self.library_edit.setText(current.library_root)
        self.ffmpeg_edit.setText(current.ffmpeg_dir)
        self.keep_sources.setChecked(current.keep_sources)
        self.require_evidence.setChecked(current.require_evidence)
        for key, box in self.numbers.items():
            box.setValue(getattr(current, key))
        self.encoder_box.setCurrentIndex(self.encoder_box.findData(current.encoder))

    def save(self) -> None:
        root = self.library_edit.text().strip()
        try:
            if root:
                if not Path(root).is_absolute():
                    self.status.setText("Укажите полный путь к папке сохранения.")
                    return
                (Path(root) / LISTS_DIR_NAME).mkdir(parents=True, exist_ok=True)
            self.settings.update(
                library_root=root,
                ffmpeg_dir=self.ffmpeg_edit.text().strip(),
                encoder=self.encoder_box.currentData(),
                keep_sources=self.keep_sources.isChecked(),
                require_evidence=self.require_evidence.isChecked(),
                **{key: box.value() for key, box in self.numbers.items()},
            )
        except OSError as error:
            log.exception("Не удалось сохранить настройки")
            self.status.setText(f"Не удалось сохранить: {error}")
            return
        self.load()
        self.status.setText("Настройки сохранены.")
