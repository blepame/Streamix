from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QAbstractItemView, QHBoxLayout, QHeaderView, QPushButton,
    QTableWidget, QTableWidgetItem,
)

from streamix.core import environment
from streamix.core.constants import CATEGORY_LABELS
from streamix.core.database import Database
from streamix.core.settings import SettingsManager
from streamix.core.twitch_url import parse_channels
from streamix.ui import workers
from streamix.ui.live_cards import LiveCards
from streamix.ui.pages.common import Page, card, label
from streamix.ui.streams import StreamList

COLUMNS = ("Название", "Стример", "Дата", "Интерес", "Длительность", "Размер")


class DashboardPage(Page):
    open_settings = Signal()
    choose_video = Signal()
    start_live = Signal(list)
    stop_analysis = Signal()

    def __init__(self, settings: SettingsManager, database: Database):
        super().__init__("Доска")
        self.settings = settings
        self.database = database
        self._check = None
        self._checked_dir = None
        self._live = False

        start_card, start_layout = card()
        start_layout.addWidget(label("Анализ"))
        self.streams = StreamList()
        self.streams.changed.connect(self._validate_urls)
        self.streams.submitted.connect(self._submit)
        start_layout.addWidget(self.streams)
        row = QHBoxLayout()
        self.start_button = QPushButton("Запустить анализ")
        self.start_button.setObjectName("primary")
        self.start_button.setEnabled(False)
        self.start_button.clicked.connect(self._submit)
        row.addWidget(self.start_button)
        self.stop_button = QPushButton("Остановить анализ")
        self.stop_button.setEnabled(False)
        self.stop_button.clicked.connect(self.stop_analysis)
        row.addWidget(self.stop_button)
        file_button = QPushButton("Выбрать видеофайл")
        file_button.clicked.connect(self.choose_video)
        row.addWidget(file_button)
        row.addStretch()
        start_layout.addLayout(row)
        self.url_status = label("", "muted")
        start_layout.addWidget(self.url_status)
        start_layout.addWidget(
            label("Видеофайл анализируется автоматически после выбора. Для трансляции вставьте ссылку и нажмите «Запустить анализ».", "muted")
        )
        self.body.addWidget(start_card)

        self.live_cards = LiveCards()
        self.body.addWidget(self.live_cards)

        stats = QHBoxLayout()
        self.clip_count = self._stat(stats, "Клипов в библиотеке")
        self.free_space = self._stat(stats, "Свободно на диске")
        self.ffmpeg_state = self._stat(stats, "FFmpeg")
        self.nvenc_state = self._stat(stats, "NVIDIA NVENC")
        self.body.addLayout(stats)

        self.folder_hint = QPushButton("Выберите папку для клипов в настройках")
        self.folder_hint.setObjectName("primary")
        self.folder_hint.clicked.connect(self.open_settings)
        self.body.addWidget(self.folder_hint)

        self.body.addWidget(label("Последние клипы"))
        self.empty_hint = label("Клипов пока нет. Вставьте ссылку на эфир или выберите видеофайл выше.", "muted")
        self.body.addWidget(self.empty_hint)
        self.table = QTableWidget(0, len(COLUMNS))
        self.table.setHorizontalHeaderLabels(COLUMNS)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table.verticalHeader().hide()
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.body.addWidget(self.table, 1)
        self.body.addStretch()

    def _stat(self, row: QHBoxLayout, title: str):
        frame, layout = card()
        layout.addWidget(label(title, "muted"))
        value = label("—", "value")
        layout.addWidget(value)
        row.addWidget(frame, 1)
        return value

    def set_live(self, active: bool) -> None:
        self._live = active
        self.streams.set_locked(active)
        self._update_start_button()

    def set_stop_state(self, running: bool, stopping: bool) -> None:
        self.stop_button.setEnabled(running and not stopping)
        self.stop_button.setText("Останавливаю…" if running and stopping else "Остановить анализ")

    def _submit(self) -> None:
        if self.start_button.isEnabled():
            self.start_live.emit(self.streams.urls())

    def _update_start_button(self) -> None:
        self.start_button.setText("Идёт анализ…" if self._live else "Запустить анализ")
        self.start_button.setEnabled(
            not self._live and bool(parse_channels(self.streams.urls())[0])
        )

    def _validate_urls(self) -> None:
        urls = self.streams.urls()
        channels, problem = parse_channels(urls)
        if not any(url.strip() for url in urls):
            self.url_status.setText("")
        elif problem:
            self.url_status.setText(problem)
        else:
            names = ", ".join(name for _, name in channels)
            self.url_status.setText(f"{'Каналы' if len(channels) > 1 else 'Канал'}: {names}")
        self._update_start_button()

    def refresh(self) -> None:
        current = self.settings.current
        self.folder_hint.setVisible(not current.library_root)
        free = environment.free_space_bytes(current.library_root)
        self.free_space.setText("—" if free is None else environment.format_size(free))
        self.clip_count.setText(str(len(self.database.existing_clips())))
        self._fill_table()
        self._check_ffmpeg(current.ffmpeg_dir)

    def _fill_table(self) -> None:
        clips = self.database.existing_clips()[:10]
        self.table.setVisible(bool(clips))
        self.empty_hint.setVisible(not clips)
        self.table.setRowCount(len(clips))
        for row, clip in enumerate(clips):
            values = (
                clip["title"], clip["streamer"], clip["stream_date"],
                CATEGORY_LABELS[clip["category"]], f"{clip['duration']:.0f} с",
                environment.format_size(clip["size_bytes"]),
            )
            for column, value in enumerate(values):
                self.table.setItem(row, column, QTableWidgetItem(value))

    def _check_ffmpeg(self, directory: str) -> None:
        if self._check is not None or directory == self._checked_dir:
            return
        self.ffmpeg_state.setText("Проверка…")
        self.nvenc_state.setText("Проверка…")
        self._checked_dir = directory
        self._check = workers.Task(environment.check_ffmpeg, directory)
        self._check.signals.done.connect(self._show_ffmpeg)
        self._check.signals.failed.connect(self._ffmpeg_failed)
        workers.start(self._check)

    def _show_ffmpeg(self, status: environment.FFmpegStatus) -> None:
        self._check = None
        found = status.ffmpeg and status.ffprobe
        self.ffmpeg_state.setText("Найден" if found else "Не найден")
        self.nvenc_state.setText("Доступен" if status.nvenc else "Недоступен")
        self._recheck_if_changed()

    def _ffmpeg_failed(self, message: str) -> None:
        self._check = None
        self.ffmpeg_state.setText("Ошибка")
        self.nvenc_state.setText("—")
        self.ffmpeg_state.setToolTip(message)
        self._recheck_if_changed()

    def _recheck_if_changed(self) -> None:
        """Папку FFmpeg могли поменять, пока шла проверка."""
        self._check_ffmpeg(self.settings.current.ffmpeg_dir)
