"""Анонимное чтение чата Twitch по IRC поверх TLS. Ничего не отправляет в чат."""

import logging
import random
import re
import socket
import ssl
import threading
import time
from collections import deque

from streamix.analysis.chat import ChatMessage

log = logging.getLogger(__name__)

HOST, PORT = "irc.chat.twitch.tv", 6697
PRIVMSG = re.compile(r"^(?:@\S+ )?:([^!\s]+)!\S+ PRIVMSG #\S+ :(.*)$")


def parse_line(line: str) -> tuple[str, str] | None:
    """(пользователь, текст) для сообщения чата, иначе None."""
    match = PRIVMSG.match(line)
    if not match:
        return None
    text = match.group(2)
    if text.startswith("\x01ACTION "):  # команда /me
        text = text[8:].rstrip("\x01")
    return match.group(1), text


def connect_twitch() -> socket.socket:
    raw = socket.create_connection((HOST, PORT), timeout=15)
    return ssl.create_default_context().wrap_socket(raw, server_hostname=HOST)


class ChatReader:
    """Читает чат в своём потоке и переподключается после обрывов."""

    def __init__(self, channel: str, connect=connect_twitch):
        self.channel = channel
        self.connected = False
        self.total = 0
        self.origin = time.monotonic()  # момент, соответствующий нулю на шкале видео
        self._connect = connect
        self._messages: deque[tuple[float, str, str]] = deque(maxlen=100_000)
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread.is_alive():
            self._thread.join(timeout=20)

    def messages(self, since: float = 0.0) -> list[ChatMessage]:
        """Сообщения с временем на шкале видео не раньше since."""
        with self._lock:
            items = list(self._messages)
        return [
            ChatMessage(moment - self.origin, user, text)
            for moment, user, text in items if moment - self.origin >= since
        ]

    def _run(self) -> None:
        delay = 1.0
        while not self._stop.is_set():
            try:
                with self._connect() as connection:
                    self._read(connection)
                    delay = 1.0
            except OSError as error:
                log.warning("Чат: %s", error)
            self.connected = False
            self._stop.wait(delay)
            delay = min(delay * 2, 30)

    def _read(self, connection: socket.socket) -> None:
        connection.settimeout(1.0)
        nickname = f"justinfan{random.randint(10000, 99999)}"
        connection.sendall(f"NICK {nickname}\r\nJOIN #{self.channel}\r\n".encode())
        buffer, last_data = b"", time.monotonic()
        while not self._stop.is_set():
            try:
                data = connection.recv(8192)
            except TimeoutError:
                if time.monotonic() - last_data > 360:  # Twitch пингует примерно раз в 5 минут
                    return
                continue
            if not data:
                return
            last_data = time.monotonic()
            *lines, buffer = (buffer + data).split(b"\r\n")
            for raw in lines:
                line = raw.decode("utf-8", "replace")
                if line.startswith("PING"):
                    connection.sendall(("PONG" + line[4:] + "\r\n").encode())
                    continue
                if f" JOIN #{self.channel}" in line or " 366 " in line:
                    self.connected = True
                parsed = parse_line(line)
                if parsed:
                    self.connected = True
                    with self._lock:
                        self._messages.append((last_data, *parsed))
                    self.total += 1
