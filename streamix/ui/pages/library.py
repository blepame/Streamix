"""Библиотека: папки стримеров и дат, поиск, фильтры, статистика, оценка клипов."""

import collections
import html
import logging
import os
import sqlite3
import tempfile
import time
from datetime import datetime
from functools import partial
from pathlib import Path

from PySide6.QtCore import QFile, QStandardPaths, Qt, QTimer, Signal
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QFileDialog, QHBoxLayout, QInputDialog, QLineEdit, QMessageBox,
    QProgressBar, QPushButton, QTreeWidget, QTreeWidgetItem,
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
from streamix.media.probe import probe
from streamix.report import build_report
from streamix.sources import tiktok
from streamix.ui import workers
from streamix.ui.editor import ClipEditor, unavailable_reason
from streamix.ui.feedback import ReasonsDialog
from streamix.detection.calibration import REASONS, brief, describe
from streamix.ui.clip_grid import ID_ROLE, PATH_ROLE, ClipGrid
from streamix.ui.pages.common import EmptyHint, Page, label
from streamix.ui.studio import StudioEditor
from streamix.ui.tiktok_panel import run_in_background
from streamix.ui.viewer import ClipViewer

log = logging.getLogger(__name__)

class LibraryPage(Page):
    tiktok_progress = Signal(int)  # из потока загрузки

    def __init__(self, database: Database, settings: SettingsManager, presets: PresetManager):
        super().__init__("Список клипов")
        self.database = database
        self.presets = presets
        self.settings = settings
        self._task = None
        self._uploading = False  # файл передаётся в TikTok: закрытие это прервёт
        self.tiktok_message = ""  # чем закончилась или на чём сейчас отправка; видно и на телефоне
        self._tracking = None    # фоновая проверка черновиков
        self.editors: dict[int, StudioEditor] = {}  # открытые окна нового редактора
        self.render_slots = None  # общая с эфирами очередь кодирования
        # Несколько клипов подряд объединяются в одно обновление.
        self._refresh_timer = QTimer(self)
        self._refresh_timer.setSingleShot(True)
        self._refresh_timer.setInterval(400)
        self._refresh_timer.timeout.connect(self._refresh_when_free)
        self.calibration = label("", "muted")
        self.body.addWidget(self.calibration)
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
        self.hide_low = QCheckBox("Скрыть ниже порога")
        self.hide_low.setChecked(settings.current.hide_low)
        self.hide_low.setToolTip(
            "Не показывать клипы с оценкой ниже порога из настроек. Клипы с ответом «Да» "
            "остаются. Файлы не удаляются."
        )
        self.hide_low.toggled.connect(self._toggle_low)
        filters.addWidget(self.hide_low)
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
        self.grid = ClipGrid(database)
        self.grid.itemDoubleClicked.connect(lambda *_: self.view())
        self.grid.rated.connect(self._rated)
        self.empty = EmptyHint(self.grid, "")
        columns.addWidget(self.grid, 1)
        self.body.addLayout(columns, 1)

        self.stats = label("", "muted")
        self.body.addWidget(self.stats)
        buttons = QHBoxLayout()
        for title, handler in (
            ("Смотреть", self.view), ("Редактировать", self.edit_clip), ("В проигрывателе", self.open_external),
            ("Открыть папку", self.open_folder), ("Переименовать…", self.rename),
            ("Удалить…", self.delete),
        ):
            button = QPushButton(title)
            button.clicked.connect(handler)
            buttons.addWidget(button)
        buttons.addStretch()
        self.grid.itemSelectionChanged.connect(self._selection_changed)
        remove = QShortcut(QKeySequence(Qt.Key.Key_Delete), self.grid)
        remove.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        remove.activated.connect(self.delete)
        self.body.addLayout(buttons)
        extra = QHBoxLayout()
        self.banner_button = QPushButton("Копия выбранного клипа с баннером")
        self.banner_button.clicked.connect(self.add_banner)
        extra.addWidget(self.banner_button)
        self.tiktok_button = QPushButton("В TikTok")
        self.tiktok_button.setToolTip("Отправить выбранный клип в черновики TikTok")
        self.tiktok_button.clicked.connect(self.send_to_tiktok)
        extra.addWidget(self.tiktok_button)
        # Появляются, когда выбрано несколько клипов (Ctrl, Shift или Ctrl+A).
        self.many = label("", "muted")
        self.many.setWordWrap(False)
        self.many_yes, self.many_no = QPushButton("Да всем"), QPushButton("Нет всем…")
        self.many_yes.clicked.connect(lambda: self.rate_selected(True))
        self.many_no.clicked.connect(lambda: self.rate_selected(False))
        for widget in (self.many, self.many_yes, self.many_no):
            widget.hide()
            extra.addWidget(widget)
        self.tiktok_info = label("", "muted")
        self.tiktok_info.setToolTip("Отправленные клипы, черновик которых в TikTok ещё не появился.")
        extra.addWidget(self.tiktok_info, 1)
        extra.addStretch()
        report_button = QPushButton("Отчёт для разработчика…")
        report_button.setToolTip(
            "Оценки, сигналы и журнал без видео, путей, ников и имени пользователя"
        )
        report_button.clicked.connect(self.save_report)
        extra.addWidget(report_button)
        self.body.addLayout(extra)
        self.status = label("", "muted")
        bottom = QHBoxLayout()
        self.progress = QProgressBar()
        self.progress.setFixedWidth(160)
        self.progress.hide()
        self.tiktok_progress.connect(self._show_progress)
        bottom.addWidget(self.progress)
        bottom.addWidget(self.status, 1)
        self.body.addLayout(bottom)
        self._clips: list = []
        self._hidden = 0  # скрыто фильтром порога
        self._described = ("", "")  # по каким ответам и какой получился текст про обучение
        # Черновик может идти часами, в том числе после перезапуска программы.
        self._track_timer = QTimer(self)
        self._track_timer.setInterval(60_000)
        self._track_timer.timeout.connect(self._check_tiktok)
        self._track_timer.start()
        QTimer.singleShot(3000, self._check_tiktok)

    @property
    def busy(self) -> bool:
        return self._task is not None or self.rendering

    @property
    def rendering(self) -> bool:
        return any(editor.rendering for editor in self.editors.values())

    @property
    def uploading(self) -> bool:
        return self._uploading

    def _summary(self) -> None:
        answers = self.database.answers()
        per_streamer = self.settings.current.per_streamer
        streamer = self._folder()[0] if per_streamer else ""
        # Проверка обучения занимает заметное время, а ответы меняются редко.
        key = repr((per_streamer, streamer, answers,
                    self.database.answers(streamer) if streamer else None))
        if key != self._described[0]:
            self._described = (key, describe(self.database, streamer))
        text = self._described[1]
        if per_streamer and not streamer:
            text += " Включены отдельные настройки: выберите папку стримера, чтобы увидеть его."
        old = sum(not a.features for a in answers)
        if old:
            text += f" Ответы по старым клипам без сохранённых сигналов ({old}) в обучении не участвуют."
        counts = collections.Counter(r for a in answers for r in a.reasons)
        common = [f"{REASONS[key].lower()} — {n}" for key, n in counts.most_common(3) if key in REASONS]
        if common:
            text += " Чаще всего не нравится: " + ", ".join(common) + "."
        # В шапке одна строка, всё остальное — в подсказке при наведении.
        self.calibration.setText(f"{brief(self._described[1])} Подробнее — наведите.")
        self.calibration.setToolTip(
            "<qt>Отметьте, был ли момент действительно интересным. Двойной щелчок открывает "
            f"просмотр.<br><br>{html.escape(text)}</qt>"
        )

    def _rated(self) -> None:
        # Только ответы: перечитывать все клипы и файлы при каждом «Да / Нет» слишком долго.
        ratings = self.database.ratings()
        self._clips = [
            clip if clip["id"] not in ratings else
            dict(clip) | dict(zip(("liked", "reasons"), ratings[clip["id"]]))
            for clip in self._clips
        ]
        self._summary()
        self._show_statistics(self._folder()[0])

    def schedule_refresh(self) -> None:
        """Появился новый клип. Скрытая страница и так обновится при открытии."""
        if self.isVisible():
            self._refresh_timer.start()

    def _refresh_when_free(self) -> None:
        # Окно причин «Нет» и редактор ссылаются на карточку: перестраивать список под ними
        # нельзя. Просмотру список не нужен, и обновлять лучше под ним: иначе после закрытия
        # карточки сдвигаются прямо под мышью.
        modal = QApplication.activeModalWidget()
        if (modal and not isinstance(modal, ClipViewer)) or QApplication.activePopupWidget():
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
        self._show_tiktok_waiting()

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

    def _toggle_low(self, on: bool) -> None:
        try:
            self.settings.update(hide_low=on)
        except OSError:
            log.exception("Не удалось запомнить фильтр порога")
        self._fill()

    def _fill(self, *_) -> None:
        streamer, day = self._folder()
        clips = library.select(
            self._clips, streamer, day, self.category.currentData(), self.search.text(),
            self.sort.currentData(),
        )
        threshold = self.settings.current.interest_threshold
        self._hidden = 0
        if self.hide_low.isChecked():
            kept = [c for c in clips if c["score"] >= threshold or c["liked"] == 1]
            self._hidden = len(clips) - len(kept)
            clips = kept
        self.empty.set_text(
            f"Все клипы здесь ниже порога {threshold}: снимите «Скрыть ниже порога»."
            if self._hidden and not clips else
            "По этому поиску ничего не нашлось." if self._clips
            else "Клипов пока нет. Запустите анализ на «Доске»."
        )
        self.grid.show_clips(clips)
        self._selection_changed()
        self._show_statistics(streamer)

    def _show_statistics(self, streamer: str) -> None:
        numbers = library.statistics(library.select(self._clips, streamer=streamer))
        title = f"Статистика {streamer}" if streamer else "Статистика по всем стримерам"
        self.stats.setText(
            f"{title}: клипов {numbers.count}, дней {numbers.days}, средняя оценка "
            f"{numbers.average_score:.0f}, высокий интерес {numbers.high}, "
            f"общая длина {numbers.duration / 60:.1f} мин, {format_size(numbers.size_bytes)}, "
            f"ответы: да {numbers.liked}, нет {numbers.disliked}."
            + (f" Скрыто ниже порога {self.settings.current.interest_threshold}: {self._hidden}."
               if self._hidden else "")
        )

    # --- действия с выбранным клипом

    def _selected(self) -> tuple[int, Path] | None:
        """Клип для действия, которое возможно только с одним."""
        items = self.grid.selectedItems()
        if len(items) != 1:
            self.status.setText("Для этого действия выберите один клип." if items
                                else "Сначала выберите клип в списке.")
            return None
        return items[0].data(ID_ROLE), Path(items[0].data(PATH_ROLE))

    def _selection_changed(self) -> None:
        count = len(self.grid.selectedItems())
        self.many.setText(f"Выбрано: {count}")
        for widget in (self.many, self.many_yes, self.many_no):
            widget.setVisible(count > 1)

    def rate_selected(self, liked: bool) -> None:
        """Один ответ сразу всем выбранным клипам."""
        ids = self.grid.selected_ids()
        if not ids:
            return
        reasons: tuple[str, ...] = ()
        if not liked:
            dialog = ReasonsDialog((), self)
            if dialog.exec() != dialog.DialogCode.Accepted:
                return
            reasons = dialog.reasons()
        try:
            for clip_id in ids:
                self.database.set_feedback(clip_id, liked, reasons)
        except sqlite3.Error:
            log.exception("Не удалось сохранить ответы")
            self.status.setText("Не удалось сохранить ответы, повторите.")
            return
        for row in range(self.grid.count()):
            if self.grid.item(row).data(ID_ROLE) in ids:
                self.grid.card(row).rating.reload()
        self._rated()
        self.status.setText(f"Ответ «{'Да' if liked else 'Нет'}» записан, клипов: {len(ids)}.")

    def view(self) -> None:
        if chosen := self._selected():
            try:
                clip = self.database.get_clip(chosen[0])
                still = clip["thumbnail_path"] if clip else None
                path, plain, title = chosen[1], False, ""
                if clip and self.settings.current.show_without_preset and not unavailable_reason(clip):
                    # без пресета: исходный фрагмент целиком, с запасом до и после клипа
                    path, plain = Path(clip["source_path"]), True
                    title = f"{chosen[1].stem} (без пресета)"
                ClipViewer(self.settings, path, self, still, None, title, plain).exec()
            except Exception as error:
                log.warning("Просмотр: %s", error)
                self.status.setText(str(error))

    def send_to_tiktok(self) -> None:
        if not (chosen := self._selected()):
            return
        folder = self.database.path.parent
        data = tiktok.load(folder)
        if not tiktok.connected(data):
            self.status.setText("Сначала подключите аккаунт: Настройки → TikTok.")
            return
        if (account := self._pick_account(data)) is None:
            return
        clip = self.database.get_clip(chosen[0])
        if self.settings.current.show_without_preset and clip and not unavailable_reason(clip):
            self._send_choosing_preset(chosen, clip, folder, account)
            return
        if QMessageBox.question(
            self, "Отправить в TikTok",
            f"Отправить «{chosen[1].name}» в черновики TikTok «{tiktok.names(data)[account]}»? "
            "Видео уйдёт на серверы TikTok. Опубликуете вы сами в приложении.",
            defaultButton=QMessageBox.StandardButton.No,
        ) != QMessageBox.StandardButton.Yes:
            return
        self._uploading = True
        self.tiktok_button.setEnabled(False)
        self.status.setText("Отправляю в TikTok…")
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.progress.show()
        self._upload = run_in_background(
            partial(tiktok.upload_draft, on_progress=self.tiktok_progress.emit, account_id=account),
            self._tiktok_finished, self._tiktok_finished, folder, chosen[1],
        )

    def _pick_account(self, data: dict) -> str | None:
        """id аккаунта TikTok; с несколькими подключёнными спрашиваем, в какой отправить."""
        listed = tiktok.names(data)
        if len(listed) == 1:
            return next(iter(listed))
        ids, titles = list(listed), list(listed.values())
        last = tiktok.pick(data)["id"]
        title, accepted = QInputDialog.getItem(
            self, "Отправить в TikTok", "В какой аккаунт отправить?", titles,
            ids.index(last), False)
        if not accepted:
            return None
        account = ids[titles.index(title)]
        tiktok.remember(self.database.path.parent, account)
        return account

    def _send_choosing_preset(self, chosen: tuple[int, Path], clip, folder: Path,
                              account: str) -> None:
        """Включён просмотр без пресета: спрашиваем, в каком виде отправить клип."""
        box = QMessageBox(
            QMessageBox.Icon.Question, "Отправить в TikTok",
            f"Загрузить «{chosen[1].name}» с пресетом или нет?\n\n"
            "С пресетом: откроется редактор, настройте кадр и нажмите «Сохранить». "
            "Без пресета: уйдёт исходное видео целиком, как есть.\n"
            "Видео уйдёт на серверы TikTok в ваши черновики, опубликуете вы сами.", parent=self)
        with_preset = box.addButton("С пресетом", QMessageBox.ButtonRole.YesRole)
        without = box.addButton("Без пресета", QMessageBox.ButtonRole.NoRole)
        box.addButton("Отмена", QMessageBox.ButtonRole.RejectRole)
        box.exec()
        if box.clickedButton() is with_preset:
            editor = ClipEditor(self.settings, self.database, self.presets, chosen[0], self)
            editor.exec()
            self.refresh()
            if editor.result_path is None:
                self.status.setText("Клип в редакторе не сохранён, отправка отменена.")
                return
            self._start_upload(folder, editor.result_path, None, account)
        elif box.clickedButton() is without:
            self._start_upload(folder, None, clip, account)

    def _start_upload(self, folder: Path, video: Path | None, clip=None, account: str = "") -> None:
        """Отправка в фоне; без video сначала вырезается исходный отрезок без пресета."""
        current = self.settings.current
        ffmpeg = find_tool("ffmpeg", current.ffmpeg_dir)
        ffprobe = find_tool("ffprobe", current.ffmpeg_dir)
        if video is None and (not ffmpeg or not ffprobe):
            self.status.setText("FFmpeg не найден.")
            return
        self._uploading = True
        self.tiktok_button.setEnabled(False)
        self.status.setText("Готовлю видео без пресета…" if video is None else "Отправляю в TikTok…")
        self.tiktok_message = self.status.text()
        self.progress.setRange(0, 0 if video is None else 100)
        self.progress.setValue(0)
        self.progress.show()
        progress = self.tiktok_progress.emit

        def job() -> str:
            if video is not None:
                return tiktok.upload_draft(folder, video, on_progress=progress, account_id=account)
            with tempfile.TemporaryDirectory(prefix="streamix-tiktok-") as temp:
                target = Path(temp) / f"{Path(clip['file_path']).stem}_source.mp4"
                info = probe(ffprobe, Path(clip["source_path"]))
                export_clip(ffmpeg, ffprobe, info, 0.0, info.duration,
                            target, Preset(), current.encoder, plain=True)
                progress(0)
                return tiktok.upload_draft(folder, target, on_progress=progress, account_id=account)

        self._upload = run_in_background(job, self._tiktok_finished, self._tiktok_finished)

    def _show_tiktok_waiting(self) -> None:
        folder = self.database.path.parent
        listed = tiktok.names(tiktok.load(folder))
        pending = sum(r.get("account") in listed for r in tiktok.waiting(folder))
        self.tiktok_info.setText(f"Ждут доставки в TikTok: {pending}" if pending else "")

    def _check_tiktok(self) -> None:
        self._show_tiktok_waiting()  # заодно: слишком старые перестают ждать
        folder = self.database.path.parent
        if self._tracking or not self.tiktok_button.isEnabled() or not tiktok.waiting(folder):
            return
        self._tracking = run_in_background(
            tiktok.check_waiting, self._tracked, self._track_failed, folder)

    def _tracked(self, rows: list) -> None:
        self._tracking = None
        self._show_tiktok_waiting()
        messages = []
        for row in rows:
            name = row.get("name") or "клип"
            if row["status"] == "FAILED":
                messages.append(f"TikTok отклонил «{name}»: {row['reason'] or 'без причины'}.")
            else:
                minutes = int((time.time() - row["sent"]) // 60)
                ago = f"{minutes // 60} ч {minutes % 60} мин" if minutes >= 60 else f"{minutes} мин"
                messages.append(f"Черновик «{name}» в TikTok (отправлен {ago} назад).")
        if messages:
            self.status.setText(" ".join(messages))

    def _track_failed(self, _message: str) -> None:
        self._tracking = None  # причина уже в журнале, попробуем через минуту

    def _show_progress(self, percent: int) -> None:
        if self.tiktok_button.isEnabled():  # запоздавший сигнал после конца отправки
            return
        if percent >= 100:  # файл передан; сколько TikTok будет его разбирать, неизвестно
            self._uploading = False  # дальше закрытие ничего не теряет: проверим после запуска
            self.progress.setRange(0, 0)
            self.status.setText("TikTok обрабатывает видео…")
            self.tiktok_message = self.status.text()
        else:
            self.progress.setRange(0, 100)  # после вырезки без пресета полоса из ожидания становится шкалой
            self.progress.setValue(percent)
            self.status.setText("Отправляю в TikTok…")

    def _tiktok_finished(self, message: str) -> None:
        self._uploading = False
        self.tiktok_button.setEnabled(True)
        self.progress.hide()
        self.status.setText(message)
        self.tiktok_message = message
        self._show_tiktok_waiting()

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
        if self.settings.current.new_editor:
            self.open_studio(chosen[0])
            return
        ClipEditor(self.settings, self.database, self.presets, chosen[0], self).exec()
        self.refresh()

    def open_studio(self, clip_id: int) -> None:
        """Новый редактор — отдельное окно: программа и анализ эфира остаются доступны."""
        editor = self.editors.get(clip_id)
        if editor is None:
            editor = StudioEditor(self.settings, self.database, self.presets, clip_id,
                                  self.render_slots)
            editor.saved.connect(self.schedule_refresh)
            editor.closed.connect(self._retire_editor)
            self.editors[clip_id] = editor
        editor.present(self.window())

    def _retire_editor(self, clip_id: int) -> None:
        editor = self.editors.pop(clip_id, None)

        def drop() -> None:  # ждём фоновые чтения: их сигналы идут в это окно
            if editor.reading:
                QTimer.singleShot(200, drop)
            else:
                editor.deleteLater()

        if editor is not None:
            drop()

    def close_editors(self) -> None:
        for editor in list(self.editors.values()):
            editor.shutdown()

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
        paths = [Path(item.data(PATH_ROLE)) for item in self.grid.selectedItems()]
        if not paths:
            self.status.setText("Сначала выберите клип в списке.")
            return
        what = f"«{paths[0].name}»" if len(paths) == 1 else f"выбранные клипы ({len(paths)})"
        answer = QMessageBox.question(self, "Удалить", f"Переместить {what} в корзину?")
        if answer == QMessageBox.StandardButton.Yes:
            self.delete_files(paths)

    def delete_files(self, paths: list[Path]) -> None:
        """В корзину, а не насовсем: ответ о клипе остаётся для обучения, файл можно вернуть."""
        moved, failed = [], 0
        for path in paths:
            clips = self.database.existing_clips()
            clip = next((c for c in clips if c["file_path"] == str(path)), None)
            if not QFile.moveToTrash(str(path)):
                failed += 1
                continue
            moved.append(path)
            # Свой исходный фрагмент уходит следом, если им не пользуется другой клип.
            if clip and clip["source_owned"] and not any(
                c["id"] != clip["id"] and c["source_path"] == clip["source_path"] for c in clips
            ):
                QFile.moveToTrash(clip["source_path"])
        if len(paths) == 1:
            message = (f"{paths[0].name} перемещён в корзину." if moved else
                       "Не удалось переместить файл в корзину: возможно, он открыт.")
        else:
            message = f"Перемещено в корзину: {len(moved)}."
            if failed:
                message += f" Не удалось: {failed}, возможно, файлы открыты."
        self.status.setText(message)
        if moved:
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
