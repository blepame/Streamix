"""Связь сервера для телефона с программой и карточка «Телефон» в настройках.

Запросы приходят в потоках сервера, а база и окна живут в главном потоке, поэтому каждое
действие передаётся туда и выполняется тем же кодом, что и кнопки на компьютере.
"""

import json
import logging
import socket
from concurrent.futures import Future
from pathlib import Path

from PySide6.QtCore import QObject, Qt, QThread, QTimer, Signal, Slot
from PySide6.QtWidgets import (
    QComboBox, QDialog, QHBoxLayout, QPushButton, QVBoxLayout, QWidget,
)

from streamix import library
from streamix.core.constants import CATEGORY_LABELS
from streamix.core.database import Database
from streamix.detection.calibration import REASONS
from streamix.phone import server
from streamix.phone.access import CODE_SECONDS, Access
from streamix.sources import tiktok
from streamix.ui.pages.common import card, label
from streamix.ui.phone_editor import PhoneEditor
from streamix.ui.theme import phone_css

log = logging.getLogger(__name__)


class _Bridge(QObject):
    wanted = Signal(object, object)

    def __init__(self):
        super().__init__()
        self.wanted.connect(self._run, Qt.ConnectionType.QueuedConnection)

    @Slot(object, object)
    def _run(self, action, result: Future) -> None:
        try:
            result.set_result(action())
        except Exception as error:  # ошибку получит поток запроса
            result.set_exception(error)

    def call(self, action):
        if QThread.currentThread() is self.thread():
            return action()
        result: Future = Future()
        self.wanted.emit(action, result)
        return result.result(timeout=30)


class PhoneApp:
    """Что телефон может делать с программой. Методы вызываются из потоков сервера."""

    def __init__(self, database: Database, library_page):
        self.database, self.page = database, library_page
        self._bridge = _Bridge()
        self.editor = PhoneEditor(database, library_page, self._bridge.call)

    def clips(self) -> dict:
        def read():
            clips = [{
                "id": c["id"], "title": c["title"], "streamer": c["streamer"],
                "date": c["stream_date"], "created": c["created_at"],
                "duration": c["duration"], "size": c["size_bytes"], "score": c["score"],
                "ai": c["ai_score"], "level": c["category"],
                "category": CATEGORY_LABELS[c["category"]],
                "liked": None if c["liked"] is None else bool(c["liked"]),
                "reasons": json.loads(c["reasons"] or "[]"),
                # меняется после пересохранения: телефон не покажет старое из памяти
                "version": Path(c["file_path"]).stat().st_mtime_ns,
            } for c in self.database.existing_clips()]
            return {"clips": clips, "reasons": REASONS}
        return self._bridge.call(read)

    def file(self, clip_id: int, kind: str) -> Path | None:
        def read():
            clip = self.database.get_clip(clip_id)
            if clip is None:
                return None
            path = clip["file_path"] if kind == "video" else clip["thumbnail_path"]
            return Path(path) if path and Path(path).is_file() else None
        return self._bridge.call(read)

    def _clip(self, clip_id: int):
        clip = self.database.get_clip(clip_id)
        if clip is None or not Path(clip["file_path"]).is_file():
            raise ValueError("Этого клипа уже нет на компьютере.")
        return clip

    def rate(self, ids: list[int], liked: bool, reasons: tuple[str, ...]) -> None:
        def write():
            for clip_id in ids:
                self._clip(clip_id)
            for clip_id in ids:
                self.database.set_feedback(
                    clip_id, liked, () if liked else tuple(r for r in reasons if r in REASONS))
            self.page.refresh()
        self._bridge.call(write)

    def rename(self, clip_id: int, title: str) -> None:
        def write():
            clip = self._clip(clip_id)
            try:
                library.rename(self.database, clip_id, Path(clip["file_path"]), title)
            except OSError as error:
                raise ValueError("Файл занят, переименовать не получилось.") from error
            self.page.refresh()
        self._bridge.call(write)

    def delete(self, ids: list[int]) -> None:
        def move():
            paths = [Path(self._clip(clip_id)["file_path"]) for clip_id in ids]
            self.page.delete_files(paths)
            if any(path.exists() for path in paths):
                raise ValueError("Не всё удалось переместить в корзину: возможно, файл открыт.")
        self._bridge.call(move)

    def tiktok_state(self) -> dict:
        def read():
            data = tiktok.load(self.database.path.parent)
            listed = tiktok.names(data)
            busy = not self.page.tiktok_button.isEnabled()
            return {
                "accounts": [{"id": key, "name": name} for key, name in listed.items()],
                "last": tiktok.pick(data)["id"] if listed else "",
                "busy": busy, "percent": max(self.page.progress.value(), 0) if busy else 0,
                "message": self.page.tiktok_message,
            }
        return self._bridge.call(read)

    def tiktok_send(self, clip_id: int, account: str) -> None:
        def start():
            folder = self.database.path.parent
            listed = tiktok.names(tiktok.load(folder))
            if account not in listed:
                raise ValueError("Аккаунт TikTok не подключён на компьютере.")
            if not self.page.tiktok_button.isEnabled():
                raise ValueError("Уже идёт отправка, дождитесь её конца.")
            path = Path(self._clip(clip_id)["file_path"])
            tiktok.remember(folder, account)
            self.page._start_upload(folder, path, None, account)
        self._bridge.call(start)


def addresses() -> list[str]:
    """Адреса компьютера в домашней сети, самый вероятный первым."""
    found = []
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.connect(("10.255.255.255", 9))  # пакеты не уходят, выбирается только адаптер
            found.append(probe.getsockname()[0])
    except OSError:
        pass
    try:
        found += socket.gethostbyname_ex(socket.gethostname())[2]
    except OSError:
        pass
    return [a for a in dict.fromkeys(found)
            if server.is_home_address(a) and not a.startswith(("127.", "169.254."))]


class PhoneService:
    """Сервер работает, пока есть подключённые телефоны или показан код.

    После отключения телефона — ещё и до закрытия программы: чтобы он узнал об этом и вышел
    на экран с кодом, а не остался со старым списком.
    """

    def __init__(self, database: Database, library_page, host: str = "0.0.0.0",
                 discovery_port: int = server.DISCOVERY_PORT):
        self.access = Access(database.path.parent)
        self.app = PhoneApp(database, library_page)
        self.host, self.discovery_port = host, discovery_port
        self.server: server.PhoneServer | None = None
        self._farewell = False

    def start(self) -> None:
        if self.server is None:
            self.server = server.start(self.access, self.app, phone_css(), self.host,
                                       self.discovery_port)

    def update(self) -> None:
        """Запускает или останавливает сервер по тому, нужен ли он сейчас."""
        if self.access.phones or self.access.waiting or self._farewell:
            try:
                self.start()
            except OSError as error:
                log.warning("Доступ с телефона не запущен: %s", error)
        else:
            self.stop()

    def forget(self, phone_id: str) -> None:
        self.access.forget(phone_id)
        self._farewell = self.server is not None
        self.update()

    def stop(self) -> None:
        self.app.editor.stop()
        if self.server is not None:
            self.server.stop()
            self.server = None


class PairDialog(QDialog):
    def __init__(self, service: PhoneService, parent: QWidget | None = None):
        super().__init__(parent)
        self.service = service
        self.setWindowTitle("Подключить телефон")
        self.setMinimumWidth(420)
        self.known = len(service.access.phones)
        code = service.access.new_code()
        service.start()
        layout = QVBoxLayout(self)
        layout.addWidget(label(
            "Телефон должен быть в той же сети Wi-Fi. Откройте на нём приложение Streamix — оно "
            "само найдёт компьютер. Без приложения откройте в браузере адрес:"))
        found = addresses()
        urls = [f"http://{a}:{service.server.port}" for a in found]
        self.address = label(
            urls[0] if urls else "Сеть не найдена: подключите компьютер к роутеру.", "heading")
        self.address.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.address)
        if urls[1:]:  # у компьютера несколько сетей, в том числе виртуальные
            layout.addWidget(label("Не открывается — попробуйте: " + ", ".join(urls[1:3]), "muted"))
        layout.addWidget(label("и введите код:"))
        self.code = label(f"{code[:3]} {code[3:]}", "value")
        layout.addWidget(self.code)
        layout.addWidget(label(
            f"Код действует {CODE_SECONDS // 60} минут. Если Windows спросит про доступ к сети, "
            "разрешите для частной сети.", "muted"))
        row = QHBoxLayout()
        row.addStretch()
        close = QPushButton("Закрыть")
        close.clicked.connect(self.reject)
        row.addWidget(close)
        layout.addLayout(row)
        self._timer = QTimer(self)
        self._timer.setInterval(500)
        self._timer.timeout.connect(self._check)
        self._timer.start()
        self.finished.connect(self._finish)

    def _check(self) -> None:
        if len(self.service.access.phones) > self.known:
            self.accept()
        elif not self.service.access.waiting:
            self.reject()

    def _finish(self, *_) -> None:
        self._timer.stop()
        self.service.access.cancel_code()
        self.service.update()


class PhoneCard:
    """Карточка в настройках: подключить телефон и отключить лишний."""

    def __init__(self, service: PhoneService):
        self.service = service
        self.frame, layout = card()
        layout.addWidget(label("Телефон", "heading"))
        layout.addWidget(label(
            "Смотреть клипы, оценивать и отправлять в TikTok с телефона по домашней сети Wi-Fi. "
            "Клипы остаются на компьютере.", "muted"))
        row = QHBoxLayout()
        self.connect_button = QPushButton("Подключить телефон")
        self.connect_button.clicked.connect(self.pair)
        row.addWidget(self.connect_button)
        self.phones = QComboBox()
        self.phones.setMinimumWidth(220)
        row.addWidget(self.phones)
        self.forget_button = QPushButton("Отключить")
        self.forget_button.clicked.connect(self.forget)
        row.addWidget(self.forget_button)
        row.addStretch()
        layout.addLayout(row)
        self.status = label("", "muted")
        layout.addWidget(self.status)
        self.show_phones()

    def show_phones(self) -> None:
        self.phones.clear()
        for phone in self.service.access.phones:
            self.phones.addItem(f"{phone['name']} · с {phone['added']}", phone["id"])
        for widget in (self.phones, self.forget_button):
            widget.setVisible(self.phones.count() > 0)

    def pair(self) -> None:
        try:
            dialog = PairDialog(self.service, self.frame)
        except OSError as error:
            log.warning("Доступ с телефона: %s", error)
            self.status.setText(f"Не получилось открыть доступ: {error}")
            return
        connected = dialog.exec() == QDialog.DialogCode.Accepted
        self.show_phones()
        self.status.setText("Телефон подключён." if connected else "")

    def forget(self) -> None:
        if not (phone_id := self.phones.currentData()):
            return
        try:
            self.service.forget(phone_id)
        except OSError as error:
            self.status.setText(f"Не получилось отключить: {error}")
            return
        self.show_phones()
        self.status.setText("Телефон отключён.")
