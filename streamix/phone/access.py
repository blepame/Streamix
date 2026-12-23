"""Кому из телефонов открыт доступ: одноразовый код и постоянные ключи.

Ключ телефона хранится только у него (в cookie); здесь — его SHA-256.
"""

import hashlib
import hmac
import json
import logging
import secrets
import threading
import time
from pathlib import Path

log = logging.getLogger(__name__)

FILE = "phones.json"
CODE_SECONDS = 300
CODE_ATTEMPTS = 5   # после стольких ошибок код сгорает: перебрать его не выйдет


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


class Access:
    def __init__(self, folder: Path):
        self.path = folder / FILE
        self._lock = threading.RLock()
        self._code, self._expires, self._attempts = "", 0.0, 0
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        data = data if isinstance(data, dict) else {}
        self.port = data.get("port") if isinstance(data.get("port"), int) else 0
        self._phones = [p for p in data.get("phones") or []
                        if isinstance(p, dict) and p.get("id") and p.get("token")]

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix(".tmp")
        temporary.write_text(json.dumps({"port": self.port, "phones": self._phones},
                                        ensure_ascii=False), encoding="utf-8")
        temporary.replace(self.path)

    def remember_port(self, port: int) -> None:
        with self._lock:
            if port != self.port:
                self.port = port
                try:
                    self._save()
                except OSError:
                    log.warning("Порт для телефона не запомнен", exc_info=True)

    @property
    def phones(self) -> list[dict]:
        with self._lock:
            return [{"id": p["id"], "name": p["name"], "added": p["added"]} for p in self._phones]

    def new_code(self) -> str:
        """Шесть цифр на пять минут; прежний код перестаёт действовать."""
        with self._lock:
            self._code = f"{secrets.randbelow(10**6):06}"
            self._expires, self._attempts = time.monotonic() + CODE_SECONDS, 0
            return self._code

    def cancel_code(self) -> None:
        with self._lock:
            self._code = ""

    @property
    def waiting(self) -> bool:
        """Код показан и ещё действует."""
        with self._lock:
            return bool(self._code) and time.monotonic() < self._expires

    def pair(self, code: str, name: str) -> str:
        """Ключ нового телефона. ValueError с понятным текстом, если код не подошёл."""
        with self._lock:
            if not self.waiting:
                raise ValueError("Код не действует. Нажмите на компьютере «Подключить телефон».")
            if not hmac.compare_digest(code.strip().encode("utf-8"), self._code.encode("utf-8")):
                self._attempts += 1
                if self._attempts >= CODE_ATTEMPTS:
                    self._code = ""
                    raise ValueError("Слишком много попыток. Получите на компьютере новый код.")
                raise ValueError("Неверный код.")
            token = secrets.token_urlsafe(32)
            self._phones.append({"id": secrets.token_hex(8), "name": name[:60],
                                 "added": time.strftime("%Y-%m-%d"), "token": _hash(token)})
            self._save()
            self._code = ""  # код одноразовый
            return token

    def allowed(self, token: str) -> bool:
        digest = _hash(token)
        with self._lock:
            return any(hmac.compare_digest(digest, p["token"]) for p in self._phones)

    def proofs(self, nonce: str) -> list[str]:
        """Доказательства для приложения, что этот компьютер знает его ключ.

        Телефон сверяет их, прежде чем отдать ключ по новому адресу: чужое устройство в сети,
        выдавшее себя за компьютер, доказать этого не сможет.
        """
        with self._lock:
            return [hmac.new(p["token"].encode("ascii"), nonce.encode("utf-8"),
                             hashlib.sha256).hexdigest() for p in self._phones]

    def forget(self, phone_id: str) -> None:
        with self._lock:
            self._phones = [p for p in self._phones if p["id"] != phone_id]
            self._save()
