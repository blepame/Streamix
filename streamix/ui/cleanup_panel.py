"""Кнопки «Очистить кэш» и «Удалить прошлые записи»."""

import logging
from datetime import date
from pathlib import Path

from PySide6.QtCore import QFile
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDialogButtonBox, QHBoxLayout, QMessageBox, QPushButton,
    QVBoxLayout,
)

from streamix import cleanup, library
from streamix.core.database import Database
from streamix.core.environment import format_size
from streamix.core.settings import SettingsManager
from streamix.ui.pages.common import card, label

log = logging.getLogger(__name__)

AGES = (("Старше 30 дней", 30), ("Старше 7 дней", 7), ("Старше 1 дня", 1), ("Все", 0))


class RecordingsDialog(QDialog):
    def __init__(self, find, parent=None):
        """find(дней, клипы, исходники) возвращает список файлов."""
        super().__init__(parent)
        self.find = find
        self.setWindowTitle("Удалить прошлые записи")
        layout = QVBoxLayout(self)
        self.age = QComboBox()
        for title, days in AGES:
            self.age.addItem(title, days)
        layout.addWidget(self.age)
        self.clips = QCheckBox("Готовые клипы (вместе с их исходниками)")
        self.sources = QCheckBox("Только исходники для редактора (клипы останутся)")
        self.sources.setChecked(True)
        layout.addWidget(self.sources)
        layout.addWidget(self.clips)
        self.summary = label("")
        layout.addWidget(self.summary)
        layout.addWidget(label(
            "Файлы переместятся в корзину: место освободится после её очистки. "
            "Твои ответы «Да / Нет» сохранятся для обучения. Без исходника монтаж клипа "
            "в редакторе продолжить нельзя.", "muted"
        ))
        buttons = QDialogButtonBox()
        self.confirm = buttons.addButton(
            "Переместить в корзину", QDialogButtonBox.ButtonRole.AcceptRole
        )
        buttons.addButton("Отмена", QDialogButtonBox.ButtonRole.RejectRole)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.age.currentIndexChanged.connect(self.update_summary)
        self.clips.toggled.connect(self.update_summary)
        self.sources.toggled.connect(self.update_summary)
        self.update_summary()

    def update_summary(self, *_) -> None:
        self.files = self.find(
            self.age.currentData(), self.clips.isChecked(), self.sources.isChecked()
        )
        self.summary.setText(
            f"Будет перемещено файлов: {len(self.files)}, "
            f"{format_size(cleanup.total_size(self.files))}."
        )
        self.confirm.setEnabled(bool(self.files))


class CleanupPanel:
    """Карточка для страницы настроек."""

    def __init__(self, settings: SettingsManager, database: Database, is_busy, parent):
        self.settings, self.database = settings, database
        self.is_busy, self.parent = is_busy, parent
        self.frame, layout = card()
        layout.addWidget(label("Очистка", "heading"))
        layout.addWidget(label(
            "Кэш — остатки записи эфира, недописанные файлы, миниатюры и исходники "
            "удалённых клипов.", "muted"
        ))
        row = QHBoxLayout()
        cache = QPushButton("Очистить кэш")
        cache.clicked.connect(self.clear_cache)
        records = QPushButton("Удалить прошлые записи…")
        records.clicked.connect(self.delete_recordings)
        row.addWidget(cache)
        row.addWidget(records)
        row.addStretch()
        layout.addLayout(row)
        self.status = label("", "muted")
        layout.addWidget(self.status)

    def _ready(self) -> str:
        """Папка сохранения, если чистить сейчас можно, иначе пустая строка."""
        root = self.settings.current.library_root
        if self.is_busy():
            self.status.setText("Сначала дождитесь окончания анализа или остановите его.")
            return ""
        if not root:
            self.status.setText("Папка сохранения не выбрана.")
        else:
            # Переименованный вручную клип не должен считаться удалённым.
            library.relink_moved(self.database, root)
        return root

    def clear_cache(self) -> None:
        if not (root := self._ready()):
            return
        files = cleanup.find_cache(root, self.database.existing_clips())
        if not files:
            self.status.setText("Кэш пуст.")
            return
        size = format_size(cleanup.total_size(files))
        answer = QMessageBox.question(
            self.parent, "Очистить кэш",
            f"Удалить временные файлы: {len(files)}, {size}? Восстановить их будет нельзя.",
        )
        if answer == QMessageBox.StandardButton.Yes:
            self.remove_cache_files(root, files)

    def remove_cache_files(self, root: str, files: list[Path]) -> None:
        size = cleanup.total_size(files)
        removed, failed = cleanup.remove_cache(root, files)
        text = f"Удалено файлов: {removed}, освобождено до {format_size(size)}."
        if failed:
            text += f" Не удалось удалить: {failed} (возможно, открыты)."
        self.status.setText(text)

    def delete_recordings(self) -> None:
        if not (root := self._ready()):
            return
        clips = self.database.existing_clips()
        dialog = RecordingsDialog(
            lambda days, with_clips, with_sources: cleanup.old_recordings(
                root, clips, days, date.today(), with_clips, with_sources
            ),
            self.parent,
        )
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.trash(dialog.files)

    def trash(self, files: list[Path]) -> None:
        failed = sum(not QFile.moveToTrash(str(path)) for path in files)
        text = f"Перемещено в корзину: {len(files) - failed}."
        if failed:
            log.warning("Не перемещены в корзину: %s файлов", failed)
            text += f" Не удалось: {failed} (возможно, открыты)."
        self.status.setText(text)
