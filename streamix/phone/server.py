"""HTTP-сервер для телефона. Без Qt: всё, что касается программы, делает объект app.

Наружу не выходит: отвечает только адресам домашней сети. Без ключа телефона доступны лишь
сама страница и ввод кода; файлы отдаются по номеру клипа, путь из запроса не берётся никогда.
"""

import ipaddress
import json
import logging
import re
import socket
import threading
from http import HTTPStatus
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from streamix.phone.access import Access

log = logging.getLogger(__name__)

WEB = Path(__file__).resolve().parents[1] / "assets" / "phone"
ICON = WEB.parent / "icon.png"
PORTS = range(8765, 8775)
DISCOVERY_PORT = 8764  # сюда приложение спрашивает «где компьютер?»
QUESTION = b"STREAMIX?"
MAX_BODY = 64 * 1024
MAX_PICTURE_BODY = 12 * 1024 * 1024  # картинка с телефона
CHUNK = 256 * 1024
COOKIE = "streamix"
PAGES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/errors.js": ("errors.js", "text/javascript; charset=utf-8"),
    "/editor.js": ("editor.js", "text/javascript; charset=utf-8"),
    "/app.css": ("app.css", "text/css; charset=utf-8"),
    "/manifest.json": ("manifest.json", "application/manifest+json"),
}


def is_home_address(address: str) -> bool:
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False
    return ip.is_private or ip.is_loopback


def is_safe_host(header: str) -> bool:
    """Только обращение по IP-адресу: чужой сайт не подменит имя на наш компьютер."""
    host = header.rsplit(":", 1)[0]
    return host == "localhost" or is_home_address(host)


def parse_range(header: str, size: int) -> tuple[int, int] | None:
    """(первый, последний байт) из «bytes=a-b»; None — такой кусок отдать нельзя."""
    match = re.fullmatch(r"bytes=(\d*)-(\d*)", header.strip())
    if not match or not any(match.groups()):
        return None
    first, last = match.groups()
    if not first:  # последние N байт
        start, end = max(size - int(last), 0), size - 1
    else:
        start, end = int(first), min(int(last), size - 1) if last else size - 1
    return (start, end) if start <= end < size else None


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "Streamix"
    sys_version = ""
    timeout = 60  # зависшее соединение не держит поток вечно

    def log_message(self, format, *args):  # в stderr у окна без консоли писать некуда
        pass

    def log_request(self, code="-", size="-"):
        """В журнал программы: что открывал телефон. Без кадров, видео и частых опросов."""
        path = self.path.split("?", 1)[0] if self.path else ""
        if not path.startswith(("/thumb/", "/video/", "/api/clips", "/api/edit/frame",
                                "/api/edit/status")):
            log.info("Телефон: %s %s -> %s", self.command, path[:80], int(code))

    # --- ответы

    def _head(self, status: int, kind: str, length: int, extra: dict | None = None) -> None:
        self.send_response(status)
        headers = {
            "Content-Type": kind, "Content-Length": str(length),
            "X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY",
            "Referrer-Policy": "no-referrer", "Cache-Control": "no-store",
            "Content-Security-Policy": "default-src 'self'; img-src 'self' blob:; frame-ancestors 'none'",
            **(extra or {}),
        }
        for name, value in headers.items():
            self.send_header(name, value)
        if self.close_connection:
            self.send_header("Connection", "close")
        self.end_headers()

    def _send(self, status: int, kind: str, body: bytes, extra: dict | None = None) -> None:
        self._head(status, kind, len(body), extra)
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, data, status: int = HTTPStatus.OK, extra: dict | None = None) -> None:
        self._send(status, "application/json; charset=utf-8",
                   json.dumps(data, ensure_ascii=False).encode("utf-8"), extra)

    def _drain(self) -> None:
        """Дочитывает тело запроса: иначе Windows оборвёт связь раньше, чем дойдёт ответ."""
        if self.command != "POST" or self._read:
            return
        self._read = True
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return
        if 0 < length <= MAX_PICTURE_BODY:
            self.rfile.read(length)

    def _error(self, status: int, message: str) -> None:
        self._drain()
        self.close_connection = True
        self._json({"error": message}, status)

    def _file(self, path: Path, kind: str) -> None:
        try:
            size = path.stat().st_size
            source = open(path, "rb")
        except OSError:
            self._error(HTTPStatus.NOT_FOUND, "Файл не найден.")
            return
        with source:
            start, end, status = 0, size - 1, HTTPStatus.OK
            extra = {"Accept-Ranges": "bytes"}
            if wanted := self.headers.get("Range"):  # без этого телефон не перематывает видео
                part = parse_range(wanted, size)
                if part is None:
                    self._send(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE, kind, b"",
                               {"Content-Range": f"bytes */{size}"})
                    return
                start, end = part
                status = HTTPStatus.PARTIAL_CONTENT
                extra["Content-Range"] = f"bytes {start}-{end}/{size}"
            self._head(status, kind, end - start + 1, extra)
            if self.command == "HEAD":
                return
            source.seek(start)
            left = end - start + 1
            while left > 0 and (chunk := source.read(min(CHUNK, left))):
                self.wfile.write(chunk)
                left -= len(chunk)

    # --- разбор запросов

    def _token(self) -> str:
        try:
            morsel = SimpleCookie(self.headers.get("Cookie", "")).get(COOKIE)
        except CookieError:
            return ""
        return morsel.value if morsel else ""

    def _allowed_source(self) -> bool:
        if not is_home_address(self.client_address[0]):
            self._error(HTTPStatus.FORBIDDEN, "Только из домашней сети.")
        elif not is_safe_host(self.headers.get("Host", "")):
            self._error(HTTPStatus.FORBIDDEN, "Откройте страницу по адресу из программы.")
        else:
            return True
        return False

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        self._guard(self._get)

    def do_POST(self):
        self._guard(self._post)

    def _guard(self, action) -> None:
        self._read = False  # прочитано ли тело этого запроса
        try:
            if self._allowed_source():
                action(self.path.split("?", 1)[0])
        except (ConnectionError, TimeoutError):
            self.close_connection = True  # телефон ушёл: это не ошибка
        except ValueError as error:  # понятный пользователю отказ
            self._error(HTTPStatus.BAD_REQUEST, str(error))
        except Exception:
            log.exception("Запрос с телефона %s", self.path)
            self._error(HTTPStatus.INTERNAL_SERVER_ERROR,
                        "Программа на компьютере не справилась, подробности в её журнале.")

    def _get(self, path: str) -> None:
        server: PhoneServer = self.server
        if path in PAGES:
            name, kind = PAGES[path]
            self._file(WEB / name, kind)
        elif path == "/theme.css":
            self._send(HTTPStatus.OK, "text/css; charset=utf-8", server.theme_css.encode("utf-8"))
        elif path == "/icon.png":
            self._file(ICON, "image/png")
        elif path == "/api/hello":
            nonce = parse_qs(urlsplit(self.path).query).get("nonce", [""])[0][:100]
            self._json({"proofs": server.access.proofs(nonce)})
        elif not server.access.allowed(self._token()):
            self._error(HTTPStatus.UNAUTHORIZED, "Телефон не подключён.")
        elif path == "/api/clips":
            self._json({**server.app.clips(), "build": server.build})
        elif path == "/api/tiktok":
            self._json(server.app.tiktok_state())
        elif path == "/api/edit/status":
            self._json(server.app.editor.status())
        elif match := re.fullmatch(r"/api/edit/(\d{1,12})", path):
            self._json(server.app.editor.open(int(match.group(1))))
        elif match := re.fullmatch(r"/(video|thumb)/(\d{1,12})", path):
            kind, clip_id = match.group(1), int(match.group(2))
            file = server.app.file(clip_id, kind)
            if file is None:
                self._error(HTTPStatus.NOT_FOUND, "Файл не найден.")
            else:
                self._file(file, "video/mp4" if kind == "video" else "image/jpeg")
        else:
            self._error(HTTPStatus.NOT_FOUND, "Нет такой страницы.")

    def _raw(self, limit: int) -> bytes:
        # Свой заголовок чужая страница без разрешения браузера не поставит (защита от CSRF).
        if self.headers.get("X-Streamix") != "1":
            raise ValueError("Запрос не со страницы Streamix.")
        length = int(self.headers.get("Content-Length") or 0)
        if not 0 < length <= limit:
            raise ValueError("Неверный размер запроса.")
        self._read = True
        return self.rfile.read(length)

    def _body(self) -> dict:
        data = json.loads(self._raw(MAX_BODY))
        if not isinstance(data, dict):
            raise ValueError("Неверный запрос.")
        return data

    def _post(self, path: str) -> None:
        server: PhoneServer = self.server
        try:
            if path == "/api/edit/picture":  # не JSON; большое тело читаем только у своих
                if not server.access.allowed(self._token()):
                    self._error(HTTPStatus.UNAUTHORIZED, "Телефон не подключён.")
                    return
                name = server.app.editor.save_picture(self._raw(MAX_PICTURE_BODY))
                self._json({"picture_file": name})
                return
            data = self._body()
            if path == "/api/pair":
                token = server.access.pair(str(data.get("code", "")),
                                           str(data.get("name") or "Телефон"))
                self._json({"ok": True}, extra={"Set-Cookie": (
                    f"{COOKIE}={token}; Max-Age=31536000; Path=/; HttpOnly; SameSite=Strict")})
                return
            if not server.access.allowed(self._token()):
                self._error(HTTPStatus.UNAUTHORIZED, "Телефон не подключён.")
                return
            if path == "/api/log":
                log.warning("Ошибка на телефоне: %s", " ".join(str(data.get("text")).split())[:600])
            elif path == "/api/rate":
                server.app.rate(_ids(data), data["liked"] is True,
                                tuple(map(str, data.get("reasons") or ())))
            elif path == "/api/rename":
                server.app.rename(int(data["id"]), str(data["title"]))
            elif path == "/api/delete":
                server.app.delete(_ids(data))
            elif path == "/api/edit/frame":
                image = server.app.editor.frame(int(data["id"]), dict(data["values"]))
                self._send(HTTPStatus.OK, "image/jpeg", image)
                return
            elif path == "/api/edit/save":
                server.app.editor.save(int(data["id"]), dict(data["values"]),
                                       data.get("copy") is True)
            elif path == "/api/tiktok":
                server.app.tiktok_send(int(data["id"]), str(data.get("account") or ""))
            else:
                self._error(HTTPStatus.NOT_FOUND, "Нет такой страницы.")
                return
        except (KeyError, TypeError) as error:
            raise ValueError("Неверный запрос.") from error
        self._json({"ok": True})


def _ids(data: dict) -> list[int]:
    ids = [int(value) for value in data["ids"]]
    if not ids:
        raise ValueError("Не выбрано ни одного клипа.")
    return ids


class _Discovery:
    """Отвечает приложению, на каком порту программа: адрес компьютера вводить не нужно."""

    def __init__(self, host: str, port: int, answer: int):
        self.socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            self.socket.bind((host, port))
        except OSError:
            self.socket.close()
            raise
        self.socket.settimeout(0.5)
        self.port = self.socket.getsockname()[1]
        self._answer = f"STREAMIX {answer}".encode("ascii")
        self._stopped = threading.Event()
        self._thread = threading.Thread(target=self._run, name="phone-discovery", daemon=True)
        self._thread.start()

    def _run(self) -> None:
        while not self._stopped.is_set():
            try:
                data, sender = self.socket.recvfrom(64)
                if data == QUESTION and is_home_address(sender[0]):
                    self.socket.sendto(self._answer, sender)
            except TimeoutError:
                continue
            except OSError:  # Windows сообщает так о недоставленном прошлом ответе
                log.debug("Поиск компьютера", exc_info=True)

    def stop(self) -> None:
        self._stopped.set()
        self._thread.join(2)
        self.socket.close()


class PhoneServer(ThreadingHTTPServer):
    daemon_threads = True
    block_on_close = False  # закрытие программы не ждёт, пока телефон досмотрит видео
    allow_reuse_address = False  # иначе Windows даёт двум программам занять один порт

    def __init__(self, host: str, port: int, access: Access, app, theme_css: str,
                 discovery_port: int = DISCOVERY_PORT):
        self.access, self.app, self.theme_css = access, app, theme_css
        # по этой метке телефон замечает, что программу обновили, и перезагружает страницу
        self.build = str(max(f.stat().st_mtime_ns for f in WEB.iterdir()))
        super().__init__((host, port), _Handler)
        try:
            self.discovery = _Discovery(host, discovery_port, self.port)
        except OSError as error:  # без поиска приложение спросит адрес само
            log.warning("Поиск компьютера из приложения не запущен: %s", error)
            self.discovery = None
        self._thread = threading.Thread(target=self.serve_forever, name="phone", daemon=True)
        self._thread.start()

    @property
    def port(self) -> int:
        return self.server_address[1]

    def handle_error(self, request, client_address):
        log.debug("Соединение с телефоном оборвалось", exc_info=True)

    def stop(self) -> None:
        if self.discovery:
            self.discovery.stop()
        self.shutdown()
        self.server_close()


def start(access: Access, app, theme_css: str, host: str = "0.0.0.0",
          discovery_port: int = DISCOVERY_PORT) -> PhoneServer:
    """Старается занять прежний порт, чтобы ярлык на телефоне продолжал работать."""
    for port in dict.fromkeys(filter(None, (access.port, *PORTS))):
        try:
            server = PhoneServer(host, port, access, app, theme_css, discovery_port)
        except OSError:
            continue
        access.remember_port(server.port)
        return server
    raise OSError("Все порты для телефона заняты.")
