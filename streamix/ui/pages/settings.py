import logging
from datetime import datetime, timezone
from pathlib import Path

from PySide6.QtCore import QTimer, Signal
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox, QComboBox, QFileDialog, QFormLayout, QHBoxLayout, QLineEdit, QMessageBox,
    QPushButton, QSpinBox,
)

from streamix import __version__
from streamix.analysis import gemini
from streamix.core import update
from streamix.core.constants import LISTS_DIR_NAME
from streamix.core.database import Database
from streamix.core.environment import find_in
from streamix.core.settings import LIMITS, SettingsManager
from streamix.ui import animations
from streamix.ui.cleanup_panel import CleanupPanel
from streamix.ui.pages.common import Page, card, label
from streamix.ui.tiktok_panel import TikTokPanel
from streamix.ui.theme import DEFAULT_THEME, THEMES, apply_theme

log = logging.getLogger(__name__)

AI_WARNING = (
    "Каждый новый клип (уменьшенная копия) и сообщения чата вокруг него будут отправляться "
    "в Google. Если исходный фрагмент сохранён, уходит он: весь кадр стрима, включая то, что "
    "не вошло в клип.\n\nНа бесплатном тарифе Google использует их для улучшения своих продуктов, "
    "и их могут читать люди. На клипах есть лица и голоса стримеров, в речи и чате могут "
    "быть имена.\n\nПо правилам Google: только с 18 лет; личные данные на бесплатный тариф "
    "отправлять нельзя; в ЕС, Великобритании и Швейцарии нужен платный тариф.\n\n"
    "Включить?"
)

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
    check_updates = Signal()  # нажата кнопка «Проверить обновления»
    ai_changed = Signal(bool)  # включили или выключили оценку ИИ, заменили ключ

    def __init__(self, settings: SettingsManager, database: Database, is_busy):
        super().__init__("Налаштунки")
        self.settings = settings
        self._key_folder = database.path.parent

        look, look_layout = card()
        look_layout.addWidget(label("Вид", "heading"))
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

        clips_card, clips = self._group("Клипы")
        select_card, select = self._group("Отбор")
        extra_card, extra = self._group("Дополнительно")

        self.library_edit = self._folder_row(clips, "Папка сохранения")
        self.numbers = {}
        for key, title, suffix in NUMBER_FIELDS:
            box = QSpinBox()
            box.setRange(*LIMITS[key])
            box.setSuffix(suffix)
            self.numbers[key] = box
            (select if key == "interest_threshold" else clips).addRow(title, box)
        self.encoder_box = QComboBox()
        for value, title in ENCODER_LABELS:
            self.encoder_box.addItem(title, value)
        clips.addRow("Кодирование видео", self.encoder_box)
        self.scoring_box = QComboBox()
        self.scoring_box.addItem("Обычная", "classic")
        self.scoring_box.addItem("Новая: речь, движение и смех в чате (проверяется)", "new")
        self.scoring_box.addItem("Смех в чате: клипы те же, оценка зависит от смеха", "chat")
        self.scoring_box.setToolTip(
            "«Смех в чате» действует только на эфирах: у видеофайлов чата нет."
        )
        select.addRow("Формула отбора", self.scoring_box)
        self.ffmpeg_edit = self._folder_row(extra, "Папка FFmpeg (пусто — найти самому)")
        self.keep_sources = QCheckBox("Хранить исходники клипов с эфира (для редактора)")
        self.keep_sources.setToolTip("Примерно 20–40 МБ на клип в папке .sources")
        clips.addRow("Редактор клипов", self.keep_sources)
        self.new_editor = QCheckBox("Новый редактор с таймлайном (пробный)")
        self.new_editor.setToolTip(
            "Кнопка «Редактировать» открывает окно с таймлайном: разрезы, удаление кусков, "
            "обрезка молчания. Без галочки — прежний редактор."
        )
        clips.addRow("", self.new_editor)
        self.without_preset = QCheckBox("Показывать видео без пресета")
        self.without_preset.setToolTip(
            "Клипы в просмотре идут прямо из исходника (папка .sources), целиком и без кадрирования. "
            "При отправке в TikTok программа спросит, загрузить с пресетом (откроется "
            "редактор) или без него. Работает для клипов, у которых сохранён исходник."
        )
        clips.addRow("Просмотр клипов", self.without_preset)
        self.require_evidence = QCheckBox("Только при смехе, крике или реакции чата")
        self.require_evidence.setToolTip(
            "Без галочки клипом станет и просто громкий момент: клипов больше, но случайных тоже."
        )
        select.addRow("Нужны доказательства", self.require_evidence)
        self.per_streamer = QCheckBox("Отдельная настройка для каждого стримера (экспериментально)")
        self.per_streamer.setToolTip(
            "Учится по вашим «Да» и «Нет» отдельно по каждому стримеру: нужно от 30 оценок, "
            "хотя бы по 8 каждого вида. Пока их мало, действует общая настройка. "
            "Прогресс виден в списке клипов, если выбрать папку стримера."
        )
        select.addRow("Обучение", self.per_streamer)
        self.save_links = QCheckBox("Запоминать вставленные ссылки на стримы")
        self.save_links.setToolTip("Ссылки появятся снова при следующем запуске программы.")
        extra.addRow("Сохранение ссылок", self.save_links)
        self.speech_text = QCheckBox("Расшифровывать речь клипов (бета, скачает модель ≈ 490 МБ)")
        self.speech_text.setToolTip(
            "Модель Whisper работает на этом компьютере, звук никуда не отправляется. "
            "Текст попадает в отчёт для разработчика, в нём могут быть имена из речи. "
            "На отбор клипов пока не влияет."
        )
        extra.addRow("Речь", self.speech_text)
        self.speech_status = label("", "muted")
        extra.addRow("", self.speech_status)
        for group in (clips_card, select_card, extra_card):
            self.body.addWidget(group)
        self._add_ai()
        self.tiktok = TikTokPanel(self._key_folder)
        self.body.addWidget(self.tiktok.frame)
        self._add_updates()

        self.status = label("Изменения сохраняются автоматически.", "muted")
        self.body.addWidget(self.status)
        self.cleanup = CleanupPanel(settings, database, is_busy, self)
        self.body.addWidget(self.cleanup.frame)
        self.body.addStretch()
        self._loading = False
        self.load()
        self._connect_autosave()

    def _group(self, title: str):
        """Карточка с заголовком и формой внутри."""
        frame, layout = card()
        layout.addWidget(label(title, "heading"))
        form = QFormLayout()
        form.setSpacing(10)
        layout.addLayout(form)
        return frame, form

    def _add_ai(self) -> None:
        frame, form = self._group("Оценка ИИ (эксперимент)")
        form.addRow(label(
            "Google Gemini смотрит новые клипы и поправляет их оценку: среднее между оценкой "
            "программы и своей. Какие моменты вырезать, он не решает. В проверке на клипах "
            "одного человека ИИ оказался не точнее простого смеха в чате.", "muted"))
        self.ai_box = QCheckBox("Отправлять новые клипы на оценку ИИ")
        self.ai_box.setChecked(self.settings.current.ai_review)
        self.ai_box.clicked.connect(self._change_ai)  # только щелчок человека, не load()
        form.addRow("Включить", self.ai_box)
        row = QHBoxLayout()
        self.ai_key = QLineEdit()
        self.ai_key.setEchoMode(QLineEdit.EchoMode.Password)
        row.addWidget(self.ai_key, 1)
        self.ai_key_button = QPushButton("Сохранить ключ")
        self.ai_key_button.clicked.connect(self._save_key)
        row.addWidget(self.ai_key_button)
        form.addRow("Свой ключ Gemini", row)
        form.addRow("", label(
            "Бесплатный ключ: aistudio.google.com/apikey. Оплату не подключайте. Ключ "
            "хранится зашифрованным на этом компьютере. Пустое поле и «Сохранить ключ» "
            "удаляют его.", "muted"))
        self.ai_status = label("", "muted")
        form.addRow("", self.ai_status)
        self._show_key_state()
        self.body.addWidget(frame)

    def _show_key_state(self) -> None:
        saved = bool(gemini.load_key(self._key_folder))
        self.ai_key.setPlaceholderText(
            "Ключ сохранён" if saved else "Вставьте ключ и нажмите «Сохранить ключ»"
        )

    def _save_key(self) -> None:
        try:
            gemini.save_key(self._key_folder, self.ai_key.text())
        except (OSError, gemini.AiError) as error:
            log.warning("Ключ ИИ не сохранён: %s", error)
            self.ai_status.setText(f"Ключ не сохранён: {error}")
            return
        self.ai_key.clear()
        self.ai_status.setText("")
        self._show_key_state()
        self.ai_changed.emit(self.settings.current.ai_review)

    def _change_ai(self, on: bool) -> None:
        if on and QMessageBox.question(
            self, "Оценка ИИ", AI_WARNING, defaultButton=QMessageBox.StandardButton.No
        ) != QMessageBox.StandardButton.Yes:
            self.ai_box.setChecked(False)
            return
        since = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S") if on else ""
        try:
            self.settings.update(ai_review=on, ai_since=since)
        except OSError:
            log.exception("Не удалось запомнить оценку ИИ")
            self.ai_box.setChecked(self.settings.current.ai_review)
            return
        self.ai_changed.emit(on)

    def _add_updates(self) -> None:
        frame, layout = card()
        layout.addWidget(label(f"Обновления · установлена версия {__version__}", "heading"))
        row = QHBoxLayout()
        self.update_box = QCheckBox("Проверять при запуске")
        self.update_box.setChecked(self.settings.current.check_updates)
        self.update_box.toggled.connect(self._change_updates)
        row.addWidget(self.update_box)
        self.update_button = QPushButton("Проверить обновления")
        self.update_button.clicked.connect(self.check_updates)
        row.addWidget(self.update_button)
        row.addStretch()
        layout.addLayout(row)
        self.update_status = label("", "muted")
        layout.addWidget(self.update_status)
        if not update.installed():
            self.update_box.setEnabled(False)
            self.update_button.setEnabled(False)
            self.update_status.setText(
                "Обновление из программы работает только после установки через StreamixSetup.exe."
            )
        self.body.addWidget(frame)

    def _change_updates(self, on: bool) -> None:
        try:
            self.settings.update(check_updates=on)
        except OSError:
            log.exception("Не удалось запомнить проверку обновлений")

    def _connect_autosave(self) -> None:
        # Короткая задержка объединяет серию щелчков по стрелкам в одно сохранение.
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(400)
        self._timer.timeout.connect(self.save)
        for box in self.numbers.values():
            box.setKeyboardTracking(False)  # не сохранять недопечатанное число
            box.valueChanged.connect(self._changed)
        self.encoder_box.currentIndexChanged.connect(self._changed)
        self.scoring_box.currentIndexChanged.connect(self._changed)
        for check in (self.keep_sources, self.new_editor, self.without_preset, self.require_evidence,
                      self.per_streamer,
                      self.save_links, self.speech_text):
            check.toggled.connect(self._changed)
        for edit in (self.library_edit, self.ffmpeg_edit):
            edit.editingFinished.connect(self._changed)

    def _changed(self, *_) -> None:
        if not self._loading:
            self._timer.start()

    def shutdown(self) -> None:
        """Сохраняет то, что ещё не успело сохраниться перед закрытием окна."""
        for box in self.numbers.values():
            box.interpretText()
        self.save()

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
                self._changed()

        button.clicked.connect(browse)
        row.addWidget(edit, 1)
        row.addWidget(button)
        form.addRow(title, row)
        return edit

    def load(self) -> None:
        self._loading = True
        current = self.settings.current
        self.library_edit.setText(current.library_root)
        self.ffmpeg_edit.setText(current.ffmpeg_dir)
        self.keep_sources.setChecked(current.keep_sources)
        self.new_editor.setChecked(current.new_editor)
        self.without_preset.setChecked(current.show_without_preset)
        self.require_evidence.setChecked(current.require_evidence)
        self.per_streamer.setChecked(current.per_streamer)
        self.save_links.setChecked(current.save_links)
        self.speech_text.setChecked(current.speech_text)
        for key, box in self.numbers.items():
            box.setValue(getattr(current, key))
        self.encoder_box.setCurrentIndex(self.encoder_box.findData(current.encoder))
        self.scoring_box.setCurrentIndex(self.scoring_box.findData(current.scoring_mode))
        self._loading = False

    def save(self) -> None:
        self._timer.stop()
        root = self.library_edit.text().strip()
        warning = ""
        try:
            if root:
                if Path(root).is_absolute():
                    (Path(root) / LISTS_DIR_NAME).mkdir(parents=True, exist_ok=True)
                else:
                    warning = "Укажите полный путь к папке сохранения, прежняя оставлена."
                    root = self.settings.current.library_root
        except OSError as error:
            log.warning("Папка сохранения: %s", error)
            warning = f"Папка сохранения недоступна, прежняя оставлена: {error}"
            root = self.settings.current.library_root
        folder = self.ffmpeg_edit.text().strip().strip('"')
        try:
            self.settings.update(
                library_root=root,
                ffmpeg_dir=folder,
                encoder=self.encoder_box.currentData(),
                scoring_mode=self.scoring_box.currentData(),
                keep_sources=self.keep_sources.isChecked(),
                new_editor=self.new_editor.isChecked(),
                show_without_preset=self.without_preset.isChecked(),
                require_evidence=self.require_evidence.isChecked(),
                per_streamer=self.per_streamer.isChecked(),
                save_links=self.save_links.isChecked(),
                speech_text=self.speech_text.isChecked(),
                **{key: box.value() for key, box in self.numbers.items()},
            )
        except OSError as error:
            log.exception("Не удалось сохранить настройки")
            self.status.setText(f"Не удалось сохранить: {error}")
            return
        if folder and not (find_in("ffmpeg", folder) and find_in("ffprobe", folder)):
            warning = (f"{warning} В указанной папке нет ffmpeg и ffprobe: "
                       "программа поищет их сама.").strip()
        if not warning:
            self.load()
        self.status.setText(warning or "Настройки сохранены.")
