"""Карточка «TikTok» в настройках: ключи приложения и подключение аккаунта."""

import logging
import threading
from pathlib import Path

from PySide6.QtWidgets import QComboBox, QFormLayout, QHBoxLayout, QLineEdit, QPushButton

from streamix.analysis import gemini
from streamix.sources import tiktok
from streamix.ui import workers
from streamix.ui.pages.common import card, label

log = logging.getLogger(__name__)


def run_in_background(function, done, failed, *args) -> workers.Task:
    """Как workers.start, но поток фоновый: ожидание входа не задерживает закрытие программы."""
    task = workers.Task(function, *args)
    task.signals.done.connect(done)
    task.signals.failed.connect(failed)
    threading.Thread(target=task.run, daemon=True).start()
    return task


class TikTokPanel:
    def __init__(self, folder: Path):
        self.folder = folder
        self._task = None
        self._cancel = threading.Event()
        self.frame, layout = card()
        layout.addWidget(label("TikTok (проверка)", "heading"))
        layout.addWidget(label(
            "Отправляет выбранный клип в черновики TikTok, публикуете вы сами. Нужны ключи "
            "вашего приложения с developers.tiktok.com, а в режиме Sandbox ваш аккаунт должен "
            "быть в Target Users. Кнопка «В TikTok» — в списке клипов.", "muted"))
        form = QFormLayout()
        layout.addLayout(form)
        self.key = QLineEdit()
        self.secret = QLineEdit()
        for edit, title in ((self.key, "Client key"), (self.secret, "Client secret")):
            edit.setEchoMode(QLineEdit.EchoMode.Password)
            form.addRow(title, edit)
        row = QHBoxLayout()
        self.save_button = QPushButton("Сохранить ключи")
        self.save_button.clicked.connect(self.save_keys)
        self.connect_button = QPushButton()
        self.connect_button.clicked.connect(self.toggle)
        row.addWidget(self.save_button)
        row.addWidget(self.connect_button)
        row.addStretch()
        form.addRow("", row)
        self.accounts = QComboBox()
        self.accounts.setToolTip("Подключённые аккаунты: при отправке клипа выбирается один из них")
        self.disconnect_button = QPushButton("Отключить")
        self.disconnect_button.clicked.connect(self.disconnect)
        line = QHBoxLayout()
        line.addWidget(self.accounts, 1)
        line.addWidget(self.disconnect_button)
        form.addRow("Аккаунты", line)
        self.status = label("", "muted")
        form.addRow("", self.status)
        self.show_state()

    def show_state(self) -> None:
        data = tiktok.load(self.folder)
        saved = bool(data.get("client_key") and data.get("client_secret"))
        for edit in (self.key, self.secret):
            edit.setPlaceholderText("Сохранён" if saved else "Вставьте и нажмите «Сохранить ключи»")
        waiting = self._task is not None
        listed = tiktok.names(data)
        self.accounts.blockSignals(True)
        self.accounts.clear()
        for account_id, name in listed.items():
            self.accounts.addItem(name, account_id)
        self.accounts.blockSignals(False)
        if not listed:
            self.accounts.addItem("нет подключённых")
        online = bool(listed)
        self.connect_button.setText(
            "Отмена" if waiting else "Подключить ещё аккаунт" if online else "Подключить аккаунт"
        )
        self.connect_button.setEnabled(waiting or saved)
        self.accounts.setEnabled(online and not waiting)
        self.disconnect_button.setEnabled(online and not waiting)
        self.save_button.setEnabled(not waiting)

    def save_keys(self) -> None:
        """Пустые оба поля удаляют ключи и вход."""
        key, secret = self.key.text().strip(), self.secret.text().strip()
        if bool(key) != bool(secret):
            self.status.setText("Заполните оба поля: Client key и Client secret.")
            return
        try:
            tiktok.save(self.folder, {"client_key": key, "client_secret": secret} if key else {})
        except (OSError, gemini.AiError) as error:
            log.warning("Ключи TikTok не сохранены: %s", error)
            self.status.setText(f"Ключи не сохранены: {error}")
            return
        self.key.clear()
        self.secret.clear()
        self.status.setText("Ключи сохранены зашифрованными." if key else "Ключи удалены.")
        self.show_state()

    def toggle(self) -> None:
        if self._task:
            self._cancel.set()
            return
        self._cancel = threading.Event()
        self.status.setText("Войдите нужным аккаунтом TikTok в открывшемся браузере…")
        self._task = run_in_background(
            tiktok.connect,
            lambda name: self._finish(f"Подключён: {name or 'аккаунт TikTok'}"), self._finish,
            self.folder, self._cancel,
        )
        self.show_state()

    def disconnect(self) -> None:
        account_id = self.accounts.currentData()
        if self._task or not account_id:
            return
        self._cancel = threading.Event()
        self.status.setText("Отключаю…")
        self._task = run_in_background(
            tiktok.disconnect, lambda _: self._finish("Аккаунт отключён."), self._finish,
            self.folder, tiktok._open, account_id,
        )
        self.show_state()

    def _finish(self, message: str) -> None:
        self._task = None
        self.status.setText(message)
        self.show_state()
