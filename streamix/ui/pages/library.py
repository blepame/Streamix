"""Библиотека: папки стримеров и дат, поиск, фильтры, статистика, оценка клипов."""

import collections
import json
import logging
import os
import sqlite3
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QFile, QSize, QStandardPaths, Qt, QTimer
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QComboBox, QFileDialog, QHBoxLayout, QHeaderView, QInputDialog, QLineEdit, QMessageBox,
    QPushButton, QTableWidget, QTableWidgetItem, QTreeWidget, QTreeWidgetItem,
)

from streamix import library
from streamix.clips.banner import banner_from_settings
from streamix.clips.exporter import export_clip, make_thumbnail
from streamix.clips.presets import Preset, PresetManager
from streamix.core.constants import CATEGORY_LABELS
from streamix.core.database import Database
from streamix.core.environment import find_tool, format_size
from streamix.core.paths import AppPaths
from streamix.core.settings import SettingsManager
from streamix.detection.events import reasons_from_features
from streamix.media.probe import probe
from streamix.report import build_report
from streamix.ui import workers
from streamix.ui.editor import ClipEditor, unavailable_reason
from streamix.detection.calibration import REASONS, describe
from streamix.ui.feedback import Rating
from streamix.ui.pages.common import Page, label
from streamix.ui.viewer import ClipViewer

log = logging.getLogger(__name__)

COLUMNS = ("Клип", "Интерес", "Длина", "Размер", "Правдива?")
RATING_COLUMN = len(COLUMNS) - 1


def _why(clip) -> str:
    """Третья строка клипа: из-за чего программа его выбрала."""
    reasons = reasons_from_features(json.loads(clip["features"] or "{}"))
    return "\nВыбран за: " + ", ".join(reasons) if reasons else ""


# Путь хранится отдельно: подсказка — это текст для человека, в ней бывает и речь клипа.
PATH_ROLE = Qt.ItemDataRole.UserRole + 1


def _said(clip, limit: int = 90) -> str:
    """Начало расшифровки речи, если она есть."""
    text = clip["transcript"] or ""
    if not text:
        return ""
    return "\nРечь: " + (text if len(text) <= limit else text[:limit].rstrip() + "…")


class LibraryPage(Page):
    def __init__(self, database: Database, settings: SettingsManager, presets: PresetManager):
        super().__init__("Список клипов")
        self.database = database
        self.presets = presets
        self.settings = settings
        self._task = None
        # Несколько клипов подряд объединяются в одно обновление.
        self._refresh_timer = QTimer(self)
        self._refresh_timer.setSingleShot(True)
        self._refresh_timer.setInterval(400)
        self._refresh_timer.timeout.connect(self._refresh_when_free)
        self.body.addWidget(label(
            "Отметьте, был ли момент действительно интересным. Двойной щелчок открывает просмотр.",
            "muted",
        ))
        self.calibration = label("", "muted")
        self.body.addWidget(self.calibration)
        report_button = QPushButton("Собрать отчёт для разработчика…")
        report_button.setToolTip(
            "Оценки, сигналы и журнал без видео, путей, ников и имени пользователя"
        )
        report_button.clicked.connect(self.save_report)
        report_row = QHBoxLayout()
        report_row.addWidget(report_button)
        report_row.addStretch()
        self.body.addLayout(report_row)

        filters = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setPlaceholderText("Поиск по названию, стримеру, дате")
        self.search.textChanged.connect(self._fill)
        filters.addWidget(self.search, 1)
        self.category = QComboBox()
        self.category.addItem("Любой интерес", "")
        for key in ("high", "normal", "low"):
            self.category.addItem(CATEGORY_LABELS[key], key)
        self.sort = QComboBox()
        for key, (title, _key, _reverse) in library.SORTS.items():
            self.sort.addItem(title, key)
        for box in (self.category, self.sort):
            box.currentIndexChanged.connect(self._fill)
            filters.addWidget(box)
        update_button = QPushButton("Обновить")
        update_button.setToolTip("Перечитать список клипов")
        update_button.clicked.connect(self.refresh)
        filters.addWidget(update_button)
        self.body.addLayout(filters)

        columns = QHBoxLayout()
        self.tree = QTreeWidget()
        self.tree.setHeaderLabel("Папки")
        self.tree.setFixedWidth(190)
        self.tree.currentItemChanged.connect(lambda *_: (self._summary(), self._fill()))
        columns.addWidget(self.tree)
        self.table = QTableWidget(0, len(COLUMNS))
        self.table.setHorizontalHeaderLabels(COLUMNS)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(RATING_COLUMN, QHeaderView.ResizeMode.Fixed)
        self.table.setColumnWidth(RATING_COLUMN, 150)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(72)
        self.table.setIconSize(QSize(36, 64))
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setMinimumHeight(380)
        self.table.cellDoubleClicked.connect(lambda *_: self.view())
        columns.addWidget(self.table, 1)
        self.body.addLayout(columns, 1)

        self.stats = label("", "muted")
        self.body.addWidget(self.stats)
        buttons = QHBoxLayout()
        for title, handler in (
            ("Смотреть", self.view), ("Редактировать", self.edit_clip), ("Открыть в проигрывателе", self.open_external),
            ("Открыть папку", self.open_folder), ("Переименовать…", self.rename),
            ("Удалить…", self.delete),
        ):
            button = QPushButton(title)
            button.clicked.connect(handler)
            buttons.addWidget(button)
        buttons.addStretch()
        self.body.addLayout(buttons)
        self.banner_button = QPushButton("Сделать копию выбранного клипа с баннером")
        self.banner_button.clicked.connect(self.add_banner)
        self.body.addWidget(self.banner_button)
        self.status = label("", "muted")
        self.body.addWidget(self.status)
        self._clips: list = []

    @property
    def busy(self) -> bool:
        return self._task is not None

    def _summary(self) -> None:
        answers = self.database.answers()
        per_streamer = self.settings.current.per_streamer
        streamer = self._folder()[0] if per_streamer else ""
        text = describe(self.database, streamer)
        if per_streamer and not streamer:
            text += " Включены отдельные настройки: выберите папку стримера, чтобы увидеть его."
        old = sum(not a.features for a in answers)
        if old:
            text += f" Ответы по старым клипам без сохранённых сигналов ({old}) в обучении не участвуют."
        counts = collections.Counter(r for a in answers for r in a.reasons)
        common = [f"{REASONS[key].lower()} — {n}" for key, n in counts.most_common(3) if key in REASONS]
        if common:
            text += " Чаще всего не нравится: " + ", ".join(common) + "."
        self.calibration.setText(text)

    def schedule_refresh(self) -> None:
        """Появился новый клип. Скрытая страница и так обновится при открытии."""
        if self.isVisible():
            self._refresh_timer.start()

    def _refresh_when_free(self) -> None:
        # Открытое окно (причины «Нет», редактор, просмотр) принадлежит строке таблицы
        # или ссылается на неё: перестраивать список под ним нельзя.
        if QApplication.activeModalWidget() or QApplication.activePopupWidget():
            self._refresh_timer.start()
        else:
            self.refresh()

    def refresh(self) -> None:
        try:
            library.relink_moved(self.database, self.settings.current.library_root)
        except (OSError, sqlite3.Error) as error:
            log.warning("Поиск переименованных клипов: %s", error)
        self._summary()
        # Файлы, удалённые вручную, не показываются; ответы по ним остаются для обучения.
        self._clips = self.database.existing_clips()
        self._fill_tree()
        self._fill()

    def _folder(self) -> tuple[str, str]:
        item = self.tree.currentItem()
        return item.data(0, Qt.ItemDataRole.UserRole) if item else ("", "")

    def _fill_tree(self) -> None:
        chosen = self._folder()
        self.tree.blockSignals(True)
        self.tree.clear()

        def add(parent, title, streamer, day):
            item = QTreeWidgetItem(parent, [title])
            item.setData(0, Qt.ItemDataRole.UserRole, (streamer, day))
            if (streamer, day) == tuple(chosen):
                self.tree.setCurrentItem(item)
            return item

        everything = add(self.tree, f"Все клипы ({len(self._clips)})", "", "")
        for streamer, days in library.folders(self._clips).items():
            node = add(self.tree, f"{streamer} ({sum(days.values())})", streamer, "")
            for day, count in days.items():
                add(node, f"{day} ({count})", streamer, day)
            node.setExpanded(True)
        if self.tree.currentItem() is None:
            self.tree.setCurrentItem(everything)
        self.tree.blockSignals(False)

    def _fill(self, *_) -> None:
        streamer, day = self._folder()
        clips = library.select(
            self._clips, streamer, day, self.category.currentData(), self.search.text(),
            self.sort.currentData(),
        )
        row = self.table.currentRow()
        selected = self.table.item(row, 0).data(Qt.ItemDataRole.UserRole) if row >= 0 else None
        scrolled = self.table.verticalScrollBar().value()
        self.table.setRowCount(0)
        self.table.setRowCount(len(clips))
        for row, clip in enumerate(clips):
            values = (
                f"{clip['title']}\n{clip['streamer']} · {clip['stream_date']}{_why(clip)}{_said(clip)}",
                f"{CATEGORY_LABELS[clip['category']]}\n{clip['score']}",
                f"{clip['duration']:.0f} с", format_size(clip["size_bytes"]),
            )
            for column, value in enumerate(values):
                item = QTableWidgetItem(value)
                item.setToolTip(clip["file_path"] + _said(clip, 2000) if column == 0 else value)
                if column == 0:
                    item.setData(Qt.ItemDataRole.UserRole, clip["id"])
                    item.setData(PATH_ROLE, clip["file_path"])
                    if clip["thumbnail_path"]:
                        item.setIcon(QIcon(clip["thumbnail_path"]))
                self.table.setItem(row, column, item)
            rating = Rating(self.database, clip["id"])
            rating.saved.connect(self._summary)
            self.table.setCellWidget(row, RATING_COLUMN, rating)
            if clip["transcript"]:
                self.table.setRowHeight(row, 92)  # четвёртая строка с речью
        for row, clip in enumerate(clips):
            if clip["id"] == selected:
                self.table.selectRow(row)
        self.table.verticalScrollBar().setValue(scrolled)
        self._show_statistics(streamer)

    def _show_statistics(self, streamer: str) -> None:
        # Статистика по базе заново: ответы могли измениться после заполнения списка.
        numbers = library.statistics(
            library.select(self.database.existing_clips(), streamer=streamer)
        )
        title = f"Статистика {streamer}" if streamer else "Статистика по всем стримерам"
        self.stats.setText(
            f"{title}: клипов {numbers.count}, дней {numbers.days}, средняя оценка "
            f"{numbers.average_score:.0f}, высокий интерес {numbers.high}, "
            f"общая длина {numbers.duration / 60:.1f} мин, {format_size(numbers.size_bytes)}, "
            f"ответы: да {numbers.liked}, нет {numbers.disliked}."
        )

    # --- действия с выбранным клипом

    def _selected(self) -> tuple[int, Path] | None:
        row = self.table.currentRow()
        if row < 0:
            self.status.setText("Сначала выберите клип в списке.")
            return None
        item = self.table.item(row, 0)
        return item.data(Qt.ItemDataRole.UserRole), Path(item.data(PATH_ROLE))

    def view(self) -> None:
        if chosen := self._selected():
            try:
                ClipViewer(self.settings, chosen[1], self).exec()
            except Exception as error:
                log.warning("Просмотр: %s", error)
                self.status.setText(str(error))

    def save_report(self) -> None:
        desktop = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DesktopLocation)
        name = f"streamix-report-{datetime.now():%Y%m%d-%H%M}.zip"
        path, _ = QFileDialog.getSaveFileName(
            self, "Сохранить отчёт", str(Path(desktop) / name), "Архив (*.zip)"
        )
        if not path:
            return
        answer = QMessageBox.question(
            self, "Лента чата",
            "Добавить в отчёт сообщения чата вокруг клипов?\n\n"
            "Ники не сохраняются, но в тексте самих сообщений могут встретиться имена.",
        )
        self.write_report(Path(path), answer == QMessageBox.StandardButton.Yes)

    def write_report(self, target: Path, include_chat: bool = False) -> None:
        try:
            count = build_report(
                self.database, self.settings.current, AppPaths.default().log_file, target,
                include_chat=include_chat,
            )
        except OSError as error:
            log.warning("Отчёт: %s", error)
            self.status.setText(f"Отчёт не сохранён: {error}")
            return
        self.status.setText(f"Отчёт сохранён ({count} клипов): {target.name}. Отправьте этот файл.")

    def edit_clip(self) -> None:
        if not (chosen := self._selected()):
            return
        reason = unavailable_reason(self.database.get_clip(chosen[0]))
        if reason:
            self.status.setText(reason)
            return
        ClipEditor(self.settings, self.database, self.presets, chosen[0], self).exec()
        self.refresh()

    def _start_file(self, path: Path) -> None:
        try:
            os.startfile(path)
        except OSError as error:
            log.warning("Не удалось открыть %s: %s", path, error)
            self.status.setText(f"Не удалось открыть: {error}")

    def open_external(self) -> None:
        if chosen := self._selected():
            self._start_file(chosen[1])

    def open_folder(self) -> None:
        if chosen := self._selected():
            self._start_file(chosen[1].parent)

    def rename(self) -> None:
        if not (chosen := self._selected()):
            return
        title, accepted = QInputDialog.getText(
            self, "Переименовать клип", "Новое название:", text=chosen[1].stem
        )
        if accepted:
            self.rename_to(*chosen, title)

    def rename_to(self, clip_id: int, path: Path, title: str) -> None:
        try:
            library.rename(self.database, clip_id, path, title)
        except (ValueError, OSError) as error:
            self.status.setText(f"Не переименовано: {error}")
            return
        self.status.setText("Клип переименован.")
        self.refresh()

    def delete(self) -> None:
        if not (chosen := self._selected()):
            return
        answer = QMessageBox.question(
            self, "Удалить клип", f"Переместить «{chosen[1].name}» в корзину?"
        )
        if answer == QMessageBox.StandardButton.Yes:
            self.delete_file(chosen[1])

    def delete_file(self, path: Path) -> None:
        """В корзину, а не насовсем: ответ о клипе остаётся для обучения, файл можно вернуть."""
        clips = self.database.existing_clips()
        clip = next((c for c in clips if c["file_path"] == str(path)), None)
        if not QFile.moveToTrash(str(path)):
            self.status.setText("Не удалось переместить файл в корзину: возможно, он открыт.")
            return
        # Свой исходный фрагмент уходит следом, если им не пользуется другой клип.
        if clip and clip["source_owned"] and not any(
            c["id"] != clip["id"] and c["source_path"] == clip["source_path"] for c in clips
        ):
            QFile.moveToTrash(clip["source_path"])
        self.status.setText(f"{path.name} перемещён в корзину.")
        self.refresh()

    def add_banner(self) -> None:
        if self._task:
            self.status.setText("Подождите.")
            return
        if not (chosen := self._selected()):
            return
        source = chosen[1]
        current = self.settings.current
        ffmpeg = find_tool("ffmpeg", current.ffmpeg_dir)
        ffprobe = find_tool("ffprobe", current.ffmpeg_dir)
        if not ffmpeg or not ffprobe:
            self.status.setText("FFmpeg не найден.")
            return
        target = source.with_name(source.stem + "_banner.mp4")

        def job():
            banner = banner_from_settings(current, ffprobe)
            info = probe(ffprobe, source)
            export_clip(ffmpeg, ffprobe, info, 0.0, info.duration, target,
                        Preset(mode="crop"), current.encoder, banner=banner)
            thumbnail = None
            if current.library_root:
                thumbnail = make_thumbnail(ffmpeg, target, info.duration, current.library_root)
            return source, target, banner, probe(ffprobe, target).duration, thumbnail

        self.status.setText("Добавляю баннер…")
        self.banner_button.setEnabled(False)
        self._task = workers.Task(job)
        self._task.signals.done.connect(self._banner_done)
        self._task.signals.failed.connect(self._banner_finished)
        workers.start(self._task)

    def _banner_done(self, result) -> None:
        source, target, banner, duration, thumbnail = result
        self.database.copy_clip(
            str(source), str(target), duration, target.stat().st_size,
            banner.description(), thumbnail,
        )
        self._banner_finished(f"Готово: {target.name}")
        self.refresh()

    def _banner_finished(self, message: str) -> None:
        self._task = None
        self.banner_button.setEnabled(True)
        self.status.setText(message)
