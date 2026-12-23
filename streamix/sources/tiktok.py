"""Отправка клипа в черновики TikTok по официальному API (Login Kit и Content Posting API).

Ключ и секрет приложения пользователь вводит свои. Вместе с токенами они лежат в файле,
зашифрованном Windows для текущей учётной записи, и в журнал не попадают. Программа только
кладёт видео в черновики: публикует его человек в самом TikTok.
"""

import hashlib
import io
import json
import logging
import secrets
import ssl
import string
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from streamix.analysis import gemini

log = logging.getLogger(__name__)

AUTHORIZE_URL = "https://www.tiktok.com/v2/auth/authorize/"
API = "https://open.tiktokapis.com/v2"
SCOPES = "user.info.basic,video.upload"
FILE = "tiktok.dat"
LOGIN_SECONDS = 300
SINGLE_LIMIT = 64 * 1024 ** 2  # до этого размера файл уходит одним куском
CHUNK = 32 * 1024 ** 2
HISTORY = "tiktok_history.json"  # что и когда отправляли; секретов в нём нет
DAY = 24 * 3600
TRACK_SECONDS = 3 * DAY  # дольше черновик не ждём
KEEP_SECONDS = 7 * DAY
DAILY_LIMIT = 5          # лимит TikTok на неразобранные черновики одного аккаунта за сутки
DELIVERED = ("SEND_TO_USER_INBOX", "PUBLISH_COMPLETE")
FINAL = (*DELIVERED, "FAILED")
# Файлы входа и истории меняют и отправка, и фоновая проверка.
_lock = threading.RLock()

ERRORS = {
    "spam_risk_too_many_pending_share":
        "В TikTok уже 5 неразобранных черновиков за сутки. Разберите их и повторите позже.",
    "spam_risk_user_banned_from_posting": "TikTok запретил этому аккаунту публикации.",
    "access_token_invalid": "Вход в TikTok устарел. Отключите аккаунт и подключите снова.",
    "scope_not_authorized": "Нет разрешения на загрузку. Подключите аккаунт снова.",
    "rate_limit_exceeded": "TikTok просит подождать: слишком много запросов.",
}


class TikTokError(Exception):
    """Сообщение, понятное пользователю."""


# --- хранение

def _migrated(data: dict) -> dict:
    """Файл до 0.5.5 хранил один аккаунт прямо в корне: переносим его в список."""
    if "accounts" not in data and data.get("refresh_token"):
        old = {key: data.pop(key) for key in ("access_token", "refresh_token", "expires_at", "name")
               if key in data}
        data["accounts"] = [{"id": "legacy", **old}]
        data["last"] = "legacy"
    return data


def load(folder: Path) -> dict:
    try:
        data = json.loads(gemini._crypt((folder / FILE).read_bytes(), protect=False))
        return _migrated(data) if isinstance(data, dict) else {}
    except (OSError, ValueError, gemini.AiError):
        return {}


def save(folder: Path, data: dict) -> None:
    path = folder / FILE
    if not data:
        path.unlink(missing_ok=True)
        return
    folder.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_bytes(gemini._crypt(json.dumps(data).encode("utf-8"), protect=True))
    temporary.replace(path)


def accounts(data: dict) -> list[dict]:
    """Подключённые аккаунты: у каждого свой id, имя и токены."""
    return [a for a in data.get("accounts") or [] if isinstance(a, dict) and a.get("refresh_token")]


def connected(data: dict) -> bool:
    return bool(accounts(data))


def names(data: dict) -> dict[str, str]:
    """id аккаунта -> имя для списка; одинаковые имена различаются номером."""
    result: dict[str, str] = {}
    for number, account in enumerate(accounts(data), 1):
        name = account.get("name") or f"Аккаунт {number}"
        result[account["id"]] = f"{name} ({number})" if name in result.values() else name
    return result


def pick(data: dict, account_id: str = "") -> dict:
    """Аккаунт по id, иначе последний использованный, иначе первый."""
    found = accounts(data)
    if not found:
        raise TikTokError("Аккаунт TikTok не подключён: Настройки → TikTok.")
    for wanted in (account_id, data.get("last")):
        for account in found:
            if wanted and account["id"] == wanted:
                return account
    return found[0]


def remember(folder: Path, account_id: str) -> None:
    """Запоминает, в какой аккаунт отправляли в последний раз."""
    with _lock:
        data = load(folder)
        if data.get("last") != account_id and any(a.get("id") == account_id for a in accounts(data)):
            data["last"] = account_id
            save(folder, data)


# --- история отправок

def history(folder: Path) -> list[dict]:
    try:
        rows = json.loads((folder / HISTORY).read_text(encoding="utf-8"))
        return [r for r in rows if isinstance(r, dict) and r.get("publish_id")
                and isinstance(r.get("sent"), (int, float))]
    except (OSError, ValueError, TypeError):
        return []


def _record(folder: Path, publish_id: str, **values) -> None:
    """Добавляет или дополняет запись. Сбой записи отправке не мешает."""
    with _lock:
        now = time.time()
        rows = [r for r in history(folder) if now - r["sent"] < KEEP_SECONDS]
        row = next((r for r in rows if r["publish_id"] == publish_id), None)
        if row is None:
            row = {"publish_id": publish_id, "sent": now}
            rows.append(row)
        row.update(values)
        try:
            folder.mkdir(parents=True, exist_ok=True)
            temporary = folder / (HISTORY + ".tmp")
            temporary.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
            temporary.replace(folder / HISTORY)
        except OSError as error:
            log.warning("История TikTok не записана: %s", error)


def sent_today(folder: Path, account_id: str) -> int:
    """Отправки из программы за последние 24 часа; отклонённые TikTok не считаются."""
    now = time.time()
    return sum(r.get("account") == account_id and now - r["sent"] < DAY
               and r.get("status") != "FAILED" for r in history(folder))


def waiting(folder: Path) -> list[dict]:
    """Переданные клипы, про черновик которых TikTok ещё не ответил."""
    now = time.time()
    return [r for r in history(folder)
            if r.get("status") not in FINAL and now - r["sent"] < TRACK_SECONDS]


def check_waiting(folder: Path, opener: Callable | None = None) -> list[dict]:
    """Спрашивает TikTok про ожидающие черновики и возвращает те, чья судьба решилась."""
    opener = opener or _open
    connected_ids = {a["id"] for a in accounts(load(folder))}
    settled = []
    for row in waiting(folder):
        if row.get("account") not in connected_ids:
            continue  # без своего аккаунта спрашивать нечем
        try:
            status = _json_call(f"{API}/post/publish/status/fetch/",
                                access_token(folder, opener, row["account"]),
                                {"publish_id": row["publish_id"]}, opener)
        except TikTokError as error:
            log.warning("TikTok %s: статус не получен: %s", row["publish_id"], error)
            continue
        value = status.get("status")
        if not value or value == row.get("status"):
            continue
        row = {**row, "status": value, "reason": status.get("fail_reason") or ""}
        _record(folder, row["publish_id"], status=value, reason=row["reason"])
        log.info("TikTok %s: %s через %.0f с после передачи", row["publish_id"], value,
                 time.time() - row["sent"])
        if value in FINAL:
            settled.append(row)
    return settled


# --- запросы

def _open(request):
    import truststore

    context = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    return urllib.request.urlopen(request, timeout=150, context=context)


def _call(url: str, opener: Callable, data: bytes | None = None, headers: dict | None = None,
          method: str | None = None) -> dict:
    request = urllib.request.Request(url, data=data, headers=headers or {}, method=method)
    try:
        with opener(request) as response:
            body = response.read()
    except urllib.error.HTTPError as error:
        body = error.read() if error.fp else b""
        if not body.lstrip().startswith(b"{"):
            raise TikTokError(f"TikTok отклонил запрос (код {error.code}).") from None
    except OSError:
        raise TikTokError("Нет связи с TikTok.") from None
    try:
        answer = json.loads(body or b"{}")
        problem = answer.get("error")
    except (ValueError, AttributeError):
        raise TikTokError("TikTok прислал непонятный ответ.") from None
    # у входа ошибка — строка, у остальных методов — объект с code == "ok" при успехе
    if isinstance(problem, dict):
        code, text = problem.get("code", ""), problem.get("message", "")
    else:
        code, text = problem or "", answer.get("error_description", "")
    if code and code != "ok":
        log.warning("TikTok: %s %s", code, str(text)[:200])
        raise TikTokError(ERRORS.get(code, f"TikTok: {text or code}"))
    return answer


def _token(fields: dict, opener: Callable) -> dict:
    answer = _call(f"{API}/oauth/token/", opener, urllib.parse.urlencode(fields).encode(),
                   {"Content-Type": "application/x-www-form-urlencoded"})
    try:
        return {
            "access_token": answer["access_token"],
            "refresh_token": answer["refresh_token"],
            "expires_at": time.time() + float(answer["expires_in"]),
        }
    except (KeyError, TypeError, ValueError):
        raise TikTokError("TikTok не выдал доступ.") from None


def _json_call(url: str, token: str, body: dict, opener: Callable) -> dict:
    return _call(url, opener, json.dumps(body).encode(), {
        "Authorization": f"Bearer {token}", "Content-Type": "application/json; charset=UTF-8",
    }).get("data") or {}


def access_token(folder: Path, opener: Callable = _open, account_id: str = "") -> str:
    with _lock:  # refresh_token одноразовый: двум потокам обновлять его нельзя
        return _access_token(folder, opener, account_id)


def _access_token(folder: Path, opener: Callable, account_id: str) -> str:
    data = load(folder)
    account = pick(data, account_id)
    if account.get("expires_at", 0) - time.time() < 120:
        account.update(_token({
            "client_key": data["client_key"], "client_secret": data["client_secret"],
            "grant_type": "refresh_token", "refresh_token": account["refresh_token"],
        }, opener))
        save(folder, data)  # старый refresh_token после обновления не действует
    return account["access_token"]


# --- вход

def authorize_url(client_key: str, redirect: str, state: str, verifier: str) -> str:
    return AUTHORIZE_URL + "?" + urllib.parse.urlencode({
        "client_key": client_key, "scope": SCOPES, "response_type": "code",
        "redirect_uri": redirect, "state": state,
        # TikTok требует SHA-256 в hex, а не base64url, как в обычном PKCE
        "code_challenge": hashlib.sha256(verifier.encode()).hexdigest(),
        "code_challenge_method": "S256",
    })


def connect(folder: Path, cancel: threading.Event, opener: Callable = _open,
            browser: Callable = webbrowser.open, seconds: float = LOGIN_SECONDS) -> str:
    """Открывает вход TikTok в браузере, ждёт ответа на 127.0.0.1 и возвращает имя аккаунта."""
    data = load(folder)
    if not data.get("client_key") or not data.get("client_secret"):
        raise TikTokError("Сначала сохраните Client key и Client secret.")
    state = secrets.token_urlsafe(24)
    alphabet = string.ascii_letters + string.digits + "-._~"
    verifier = "".join(secrets.choice(alphabet) for _ in range(64))
    answer: dict[str, str] = {}

    class Handler(BaseHTTPRequestHandler):
        timeout = 5

        def do_GET(self):
            url = urllib.parse.urlsplit(self.path)
            query = dict(urllib.parse.parse_qsl(url.query))
            # чужой запрос без нашего state вход не прерывает
            ok = url.path == "/callback/" and query.get("state") == state
            if ok:
                answer.update(query)
            self.send_response(200 if ok else 404)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            if ok:
                self.wfile.write("Готово. Вернитесь в Streamix, эту вкладку можно закрыть."
                                 .encode("utf-8"))

        def log_message(self, *_):  # в адресе код входа, в журнал он не нужен
            pass

    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        server.timeout = 0.5
        redirect = f"http://127.0.0.1:{server.server_port}/callback/"
        browser(authorize_url(data["client_key"], redirect, state, verifier))
        deadline = time.monotonic() + seconds
        while not answer and not cancel.is_set() and time.monotonic() < deadline:
            server.handle_request()
    if cancel.is_set():
        raise TikTokError("Вход отменён.")
    if not answer:
        raise TikTokError("TikTok не ответил. Попробуйте подключить ещё раз.")
    if "code" not in answer:
        reason = answer.get("error_description") or answer.get("error") or "доступ не выдан"
        raise TikTokError(f"Вход не выполнен: {reason}")
    token = _token({
        "client_key": data["client_key"], "client_secret": data["client_secret"],
        "code": answer["code"], "grant_type": "authorization_code",
        "redirect_uri": redirect, "code_verifier": verifier,
    }, opener)
    open_id = name = ""
    try:
        user = _call(f"{API}/user/info/?fields=open_id,display_name", opener,
                     headers={"Authorization": f"Bearer {token['access_token']}"})
        info = user["data"]["user"]
        open_id, name = str(info.get("open_id", "")), str(info.get("display_name", ""))
    except (TikTokError, KeyError, TypeError, AttributeError) as error:
        log.warning("Имя аккаунта TikTok не получено: %s", error)
    account = {"id": open_id or "acc-" + secrets.token_hex(4), "name": name, **token}
    with _lock:
        data = load(folder)  # пока ждали вход, токены других аккаунтов могли обновиться
        # тот же аккаунт при повторном входе обновляется, а не дублируется
        data["accounts"] = [a for a in data.get("accounts") or [] if a.get("id") != account["id"]]
        data["accounts"].append(account)
        data["last"] = account["id"]
        save(folder, data)
    return name


def disconnect(folder: Path, opener: Callable = _open, account_id: str = "") -> None:
    """Отзывает доступ и забывает токены аккаунта (без id — всех); ключи приложения остаются."""
    with _lock:
        _disconnect(folder, opener, account_id)


def _disconnect(folder: Path, opener: Callable, account_id: str) -> None:
    data = load(folder)
    leaving = [a for a in accounts(data) if not account_id or a["id"] == account_id]
    for account in leaving:
        try:
            fields = {"client_key": data["client_key"], "client_secret": data["client_secret"],
                      "token": account["access_token"]}
            _call(f"{API}/oauth/revoke/", opener, urllib.parse.urlencode(fields).encode(),
                  {"Content-Type": "application/x-www-form-urlencoded"})
        except (TikTokError, KeyError) as error:
            log.warning("Доступ TikTok не отозван: %s", error)
    left = [a for a in data.get("accounts") or [] if a not in leaving]
    kept = {k: data[k] for k in ("client_key", "client_secret") if k in data}
    if left:
        kept["accounts"] = left
        kept["last"] = data["last"] if any(a["id"] == data.get("last") for a in left) else left[0]["id"]
    save(folder, kept)


# --- загрузка

def chunks(size: int) -> list[tuple[int, int]]:
    """(первый байт, последний байт); хвост достаётся последнему куску."""
    if size <= SINGLE_LIMIT:
        return [(0, size - 1)]
    count = size // CHUNK
    return [(i * CHUNK, size - 1 if i == count - 1 else (i + 1) * CHUNK - 1)
            for i in range(count)]


class _Counted(io.BytesIO):
    """Кусок файла, который сообщает, сколько байт уже отдано в сеть."""

    def __init__(self, data: bytes, on_read: Callable[[int], None]):
        super().__init__(data)
        self._on_read = on_read

    def read(self, size: int = -1) -> bytes:
        block = super().read(size)
        self._on_read(self.tell())
        return block


def upload_draft(folder: Path, video: Path, opener: Callable = _open,
                 pause: Callable = time.sleep,
                 on_progress: Callable[[int], None] = lambda percent: None,
                 account_id: str = "") -> str:
    """Кладёт клип в черновики и возвращает сообщение о том, что получилось."""
    try:
        size = video.stat().st_size
    except OSError:
        raise TikTokError("Файл клипа не найден.") from None
    if not size:
        raise TikTokError("Файл клипа пуст.")
    token = access_token(folder, opener, account_id)
    account = pick(load(folder), account_id)["id"]
    parts = chunks(size)
    started = _json_call(f"{API}/post/publish/inbox/video/init/", token, {"source_info": {
        "source": "FILE_UPLOAD", "video_size": size,
        "chunk_size": size if len(parts) == 1 else CHUNK, "total_chunk_count": len(parts),
    }}, opener)
    if not started.get("upload_url") or not started.get("publish_id"):
        raise TikTokError("TikTok не принял клип.")
    # Время по этапам: по нему видно, задерживается отправка у нас или черновик у TikTok.
    begun, publish_id = time.monotonic(), started["publish_id"]
    log.info("TikTok %s: отправка %.1f МБ", publish_id, size / 1024 ** 2)
    with video.open("rb") as source:
        for first, last in parts:
            request = urllib.request.Request(
                started["upload_url"], method="PUT",
                data=_Counted(source.read(last - first + 1),
                              # 100 — только когда TikTok принял всё
                              lambda sent, first=first: on_progress(min((first + sent) * 100 // size, 99))),
                headers={"Content-Type": "video/mp4", "Content-Length": str(last - first + 1),
                         "Content-Range": f"bytes {first}-{last}/{size}"},
            )
            try:
                with opener(request) as response:
                    response.read()
            except urllib.error.HTTPError as error:
                raise TikTokError(f"Загрузка прервана (код {error.code}).") from None
            except OSError:
                raise TikTokError("Связь прервалась во время загрузки.") from None
    on_progress(100)
    log.info("TikTok %s: файл передан за %.0f с", publish_id, time.monotonic() - begun)
    _record(folder, publish_id, account=account, name=video.stem, status="PROCESSING_UPLOAD")
    uploaded, seen = time.monotonic(), None
    for _ in range(20):  # около минуты: TikTok разбирает видео после загрузки
        pause(3)
        try:
            status = _json_call(f"{API}/post/publish/status/fetch/", token,
                                {"publish_id": publish_id}, opener)
        except TikTokError as error:  # файл уже у TikTok: это не повод отправлять его снова
            log.warning("TikTok %s: статус не получен: %s", publish_id, error)
            continue
        if status.get("status") != seen:
            seen = status.get("status")
            log.info("TikTok %s: %s через %.0f с после передачи", publish_id, seen,
                     time.monotonic() - uploaded)
            if seen:
                _record(folder, publish_id, status=seen)
        if status.get("status") in ("SEND_TO_USER_INBOX", "PUBLISH_COMPLETE"):
            return "Клип в TikTok: откройте уведомление во «Входящих» и опубликуйте."
        if status.get("status") == "FAILED":
            raise TikTokError(f"TikTok отклонил видео: {status.get('fail_reason') or 'без причины'}")
    log.info("TikTok %s: за минуту черновик не доставлен, статус %s", publish_id, seen)
    return ("Клип загружен, TikTok ещё обрабатывает его. Программа проверит сама и напишет здесь, "
            "когда черновик придёт.")
