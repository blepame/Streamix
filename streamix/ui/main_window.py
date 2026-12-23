"""Главное окно и навигация между разделами."""

import logging

from PySide6.QtCore import QByteArray, QSize, Qt, QThreadPool, QTimer
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QLabel,
    QHBoxLayout, QListWidget, QMainWindow, QMessageBox, QScrollArea, QStackedWidget, QVBoxLayout, QWidget,
)

from streamix.clips.presets import PresetManager
from streamix.core.constants import APP_NAME
from streamix.core.database import Database
from streamix.core.settings import SettingsManager
from streamix.ui.animations import NavIndicator, switch_page
from streamix.ui.pages.analysis import AnalysisPage
from streamix.ui.pages.presets import PresetsPage
from streamix.ui.pages.dashboard import DashboardPage
from streamix.ui.pages.library import LibraryPage
from streamix.ui.pages.settings import SettingsPage
from streamix.ui.phone_link import PhoneCard, PhoneService
from streamix.ui.ai_review import AiService
from streamix.ui.speech import SpeechService
from streamix.ui.updater import Updater
from streamix.ui.version_box import VersionBox
from streamix.ui import nav_icons
from streamix.ui.theme import ASSETS, nav_colors

log = logging.getLogger(__name__)


class MainWindow(QMainWindow):
    def __init__(self, settings: SettingsManager, database: Database):
        super().__init__()
        self.settings = settings
        self.setWindowTitle(APP_NAME)
        self.resize(1180, 760)
        self.setMinimumSize(920, 620)

        self.dashboard = DashboardPage(settings, database)
        self.settings_page = SettingsPage(
            settings, database,
            lambda: self.analysis.busy or self.library_page.busy,
        )
        presets = PresetManager(settings.path.with_name("presets.json"))
        self.analysis = AnalysisPage(settings, database, presets)
        self.presets_page = PresetsPage(settings, presets)
        self.presets_page.set_data_root(database.path.parent)
        self.library_page = LibraryPage(database, settings, presets)
        self.library_page.render_slots = self.analysis.live.render_slots
        self.phone = PhoneService(database, self.library_page)
        self.phone_card = PhoneCard(self.phone)
        body = self.settings_page.body
        body.insertWidget(body.count() - 1, self.phone_card.frame)  # перед пустым местом внизу
        self.phone.update()  # телефоны уже подключали: сразу принимаем их снова
        pages = (
            ("Доска", self.dashboard),
            ("Анализируй", self.analysis),
            ("Список клипов", self.library_page),
            ("Пресеты", self.presets_page),
            ("Налаштунки", self.settings_page),
        )

        central = QWidget()
        layout = QHBoxLayout(central)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self.navigation = QListWidget()
        self.navigation.setObjectName("nav")
        self.stack = QStackedWidget()
        for title, page in pages:
            self.navigation.addItem(title)
            # Без явной высоты пункты могли наехать друг на друга при запуске.
            self.navigation.item(self.navigation.count() - 1).setSizeHint(QSize(0, 40))
            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setFrameShape(QScrollArea.Shape.NoFrame)
            scroll.setWidget(page)
            self.stack.addWidget(scroll)
        self.updater = Updater(self, lambda: (
            self.analysis.busy or self.library_page.busy or self.library_page.uploading
        ))
        self.version_box = VersionBox(self.updater.can_install)
        if not settings.current.check_updates:
            self.version_box.show_state("off")
        sidebar = QWidget()
        sidebar.setFixedWidth(200)
        column = QVBoxLayout(sidebar)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(0)
        brand = QWidget()
        brand.setObjectName("brand")
        brand.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        top = QHBoxLayout(brand)
        top.setContentsMargins(16, 16, 16, 8)
        top.setSpacing(10)
        logo = QLabel()
        picture = QPixmap(str(ASSETS / "icon.png")).scaled(
            64, 64, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation
        )
        picture.setDevicePixelRatio(2)
        logo.setPixmap(picture)
        top.addWidget(logo)
        name = QLabel(APP_NAME)
        name.setObjectName("brandName")
        top.addWidget(name, 1)
        column.addWidget(brand)
        column.addWidget(self.navigation, 1)
        column.addWidget(self.version_box)
        layout.addWidget(sidebar)
        layout.addWidget(self.stack, 1)
        self.setCentralWidget(central)

        self.navigation.setIconSize(QSize(nav_icons.SIZE, nav_icons.SIZE))
        self._paint_icons()
        self.settings_page.theme_box.currentIndexChanged.connect(lambda _: self._paint_icons())
        self.nav_indicator = NavIndicator(self.navigation)
        self.navigation.currentRowChanged.connect(self._show_page)
        self.dashboard.open_settings.connect(
            lambda: self.navigation.setCurrentRow(self._index(self.settings_page))
        )
        self.dashboard.choose_video.connect(self._choose_video)
        self.dashboard.start_live.connect(self._start_live)
        self.analysis.live_changed.connect(self.dashboard.set_live)
        self.analysis.stop_state.connect(self.dashboard.set_stop_state)
        self.dashboard.stop_analysis.connect(self.analysis.stop)
        self.analysis.live.streams_changed.connect(self.dashboard.live_cards.show_streams)
        self.analysis.live.streams_changed.connect(self.dashboard.show_live)
        self.dashboard.live_cards.stop_requested.connect(self.analysis.live.stop_channel)
        self._link_streams(self.dashboard.streams, self.analysis.live.streams)
        self._restore_links()
        self._link_waiting(self.dashboard.streams.wait_box, self.analysis.live.streams.wait_box)
        self.speech = SpeechService(database.path, settings)
        self.speech.status.connect(self.settings_page.speech_status.setText)
        self.speech.transcribed.connect(self.library_page.schedule_refresh)
        self.settings_page.speech_text.toggled.connect(self.speech.set_enabled)
        if settings.current.speech_text:
            self.speech.set_enabled(True)
        self.ai = AiService(database.path, settings)
        self.ai.status.connect(self.settings_page.ai_status.setText)
        self.ai.scored.connect(self.library_page.schedule_refresh)
        self.settings_page.ai_changed.connect(self.ai.set_enabled)
        if settings.current.ai_review:
            self.ai.set_enabled(True)
        # Списки обновляются сразу, а не только при переходе на вкладку.
        self.analysis.clip_added.connect(self.library_page.schedule_refresh)
        self.analysis.clip_added.connect(self._refresh_dashboard)
        self.navigation.setCurrentRow(0)
        self.updater.status.connect(self.version_box.show_state)
        self.version_box.update_requested.connect(self.updater.update_now)
        self.settings_page.check_updates.connect(lambda: self.updater.check(manual=True))
        self.updater.message.connect(self.settings_page.update_status.setText)

        if settings.current.window_geometry:
            geometry = QByteArray.fromBase64(settings.current.window_geometry.encode("ascii", "ignore"))
            self.restoreGeometry(geometry)

    def _paint_icons(self) -> None:
        normal, selected = nav_colors(self.settings_page.theme_box.currentData())
        for number in range(self.navigation.count()):
            self.navigation.item(number).setIcon(nav_icons.icon(number, normal, selected))

    def _link_waiting(self, first, second) -> None:
        """Галочка «Ждать начала эфира» общая для обеих страниц и запоминается."""
        def changed(checked: bool) -> None:
            first.setChecked(checked)
            second.setChecked(checked)
            if checked == self.settings.current.wait_stream:
                return
            try:
                self.settings.update(wait_stream=checked)
            except OSError:
                log.exception("Не удалось сохранить настройку ожидания эфира")

        changed(self.settings.current.wait_stream)
        first.toggled.connect(changed)
        second.toggled.connect(changed)

    def _restore_links(self) -> None:
        """Возвращает сохранённые ссылки и дальше запоминает изменения, если это включено."""
        current = self.settings.current
        if current.save_links and current.saved_links:
            self.dashboard.streams.set_urls(current.saved_links.splitlines())
        # Задержка объединяет набор по буквам; она длиннее задержки сохранения настроек,
        # поэтому после щелчка по галочке здесь уже видно новое значение.
        self._links_timer = QTimer(self)
        self._links_timer.setSingleShot(True)
        self._links_timer.setInterval(800)
        self._links_timer.timeout.connect(self._save_links)
        self.dashboard.streams.changed.connect(self._links_timer.start)
        self.settings_page.save_links.toggled.connect(lambda _: self._links_timer.start())

    def _save_links(self) -> None:
        self._links_timer.stop()
        urls = (url.strip() for url in self.dashboard.streams.urls())
        # Выключенное сохранение стирает и то, что было запомнено раньше.
        links = "\n".join(filter(None, urls)) if self.settings.current.save_links else ""
        if links == self.settings.current.saved_links:
            return
        try:
            self.settings.update(saved_links=links)
        except OSError:
            log.exception("Не удалось сохранить ссылки")

    def _refresh_dashboard(self) -> None:
        if self.dashboard.isVisible():
            self.dashboard.refresh()

    def _index(self, page) -> int:
        return next(i for i in range(self.stack.count()) if self.stack.widget(i).widget() is page)

    def _show_page(self, index: int) -> None:
        switch_page(self.stack, index)
        self.stack.currentWidget().widget().refresh()

    def _choose_video(self) -> None:
        self.navigation.setCurrentRow(self._index(self.analysis))
        self.analysis.choose_file()

    def _start_live(self, urls: list) -> None:
        self.navigation.setCurrentRow(self._index(self.analysis))
        if not self.analysis.busy:
            self.analysis.live.streams.set_urls(urls)
        self.analysis.live.start()

    def _link_streams(self, first, second) -> None:
        """Ссылки, вставленные на одной странице, сразу видны на другой."""
        def follow(source, target):
            def copy() -> None:
                if not self._copying:
                    self._copying = True
                    try:
                        target.mirror(source.urls())
                        target.changed.emit()
                    finally:
                        self._copying = False

            source.changed.connect(copy)

        self._copying = False
        follow(first, second)
        follow(second, first)

    def closeEvent(self, event) -> None:
        if self.analysis.busy and self.isVisible():
            buttons = QMessageBox.StandardButton
            if QMessageBox.question(
                self, APP_NAME, "Идёт анализ. Остановить его и закрыть программу?",
                defaultButton=buttons.No,
            ) != buttons.Yes:
                event.ignore()
                return
        if self.library_page.uploading and self.isVisible():
            buttons = QMessageBox.StandardButton
            if QMessageBox.question(
                self, APP_NAME,
                "Идёт отправка в TikTok. Если закрыть программу, она прервётся. Закрыть?",
                defaultButton=buttons.No,
            ) != buttons.Yes:
                event.ignore()
                return
        if self.library_page.rendering and self.isVisible():
            buttons = QMessageBox.StandardButton
            if QMessageBox.question(
                self, APP_NAME,
                "Редактор ещё сохраняет клип. Прервать сохранение и закрыть программу?",
                defaultButton=buttons.No,
            ) != buttons.Yes:
                event.ignore()
                return
        self.phone.stop()
        self.library_page.close_editors()
        # Дожидаемся остановки FFmpeg, чтобы не остался процесс и временный файл.
        self.updater.shutdown()
        self.speech.shutdown()
        self.ai.shutdown()
        self.analysis.shutdown()
        self.presets_page.shutdown()
        self.settings_page.shutdown()
        self._save_links()
        self.analysis.live.wait()
        QThreadPool.globalInstance().waitForDone(60000)
        geometry = bytes(self.saveGeometry().toBase64()).decode("ascii")
        try:
            self.settings.update(window_geometry=geometry)
        except OSError:
            log.exception("Не удалось сохранить положение окна")
        super().closeEvent(event)
