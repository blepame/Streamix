"""Обновление установленной программы из релизов GitHub.

Спрашивается только номер последнего релиза: никаких сведений о пользователе не отправляется.
Скачанный установщик запускается, только если совпали размер и SHA-256, указанные GitHub.
"""

import hashlib
import json
import logging
import os
import ssl
import subprocess
import sys
import tempfile
import threading
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import truststore

log = logging.getLogger(__name__)

REPOSITORY = "blepame/Streamix"
LATEST_URL = f"https://api.github.com/repos/{REPOSITORY}/releases/latest"
DOWNLOAD_PREFIX = f"https://github.com/{REPOSITORY}/releases/download/"
ASSET_NAME = "StreamixSetup.exe"
MUTEX_NAME = "StreamixRunning"  # его освобождения ждёт установщик (packaging\installer.iss)
UPDATE_SWITCH = "/UPDATE"       # установщик сам запустит программу после обновления
MAX_BYTES = 1024 ** 3


class UpdateError(Exception):
    """Сообщение, понятное пользователю."""


@dataclass(frozen=True)
class Release:
    version: str
    notes: str
    url: str
    size: int
    sha256: str


def parse_version(text: str) -> tuple[int, ...]:
    """(0, 4, 2) из "v0.4.2"; пустой кортеж, если это не номер версии."""
    parts = text.strip().removeprefix("v").split(".")
    return tuple(map(int, parts)) if all(p.isdigit() for p in parts) else ()


def is_newer(candidate: str, current: str) -> bool:
    return bool(parse_version(candidate)) and parse_version(candidate) > parse_version(current)


def installed() -> bool:
    """Только установленную установщиком программу можно обновить им же."""
    return bool(getattr(sys, "frozen", False)) and (
        Path(sys.executable).with_name("unins000.exe").is_file()
    )


def open_url(url: str):
    request = urllib.request.Request(url, headers={"User-Agent": "Streamix-updater"})
    # Сертификат проверяет сама Windows, как в браузере: она докачивает недостающие корневые
    # сертификаты и знает добавленные антивирусом, а проверка Python этого не умеет.
    context = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    return urllib.request.urlopen(request, timeout=20, context=context)


def _certificate_failed(error: Exception) -> bool:
    return isinstance(getattr(error, "reason", error), ssl.SSLCertVerificationError)


CERTIFICATE_MESSAGE = (
    "Windows не доверяет сертификату GitHub. Проверьте дату на компьютере и проверку "
    "HTTPS в антивирусе."
)


def latest_release(opener: Callable = open_url) -> Release:
    try:
        with opener(LATEST_URL) as response:
            data = json.loads(response.read(4 * 1024 ** 2))
        asset = next(a for a in data["assets"] if a["name"] == ASSET_NAME)
        kind, _, digest = str(asset.get("digest") or "").partition(":")
        release = Release(
            str(data["tag_name"]).removeprefix("v"), str(data.get("body") or "").strip(),
            str(asset["browser_download_url"]), int(asset["size"]), digest.lower(),
        )
    except StopIteration:
        raise UpdateError("В последнем релизе нет установщика.") from None
    except (OSError, ValueError, KeyError, TypeError) as error:
        log.warning("Проверка обновлений: %s", error)
        if _certificate_failed(error):
            raise UpdateError(CERTIFICATE_MESSAGE) from error
        raise UpdateError("Не удалось проверить обновления. Проверьте интернет.") from error
    if not release.url.startswith(DOWNLOAD_PREFIX) or kind != "sha256" or len(digest) != 64 \
            or not 0 < release.size <= MAX_BYTES or not parse_version(release.version):
        raise UpdateError("Релиз описан неполно, обновление не скачивается.")
    return release


def download_folder() -> Path:
    return Path(tempfile.gettempdir()) / "StreamixUpdate"


def download(
    release: Release, folder: Path, cancel: threading.Event,
    on_progress: Callable[[float], None] | None = None, opener: Callable = open_url,
) -> Path | None:
    """Путь к проверенному установщику; None, если отменили."""
    target = folder / f"StreamixSetup-{release.version}.exe"
    partial = target.with_suffix(".part")
    digest, received = hashlib.sha256(), 0
    try:
        folder.mkdir(parents=True, exist_ok=True)
        for old in folder.iterdir():  # прошлые обновления больше не нужны
            old.unlink(missing_ok=True)
        with opener(release.url) as response, partial.open("wb") as output:
            while chunk := response.read(256 * 1024):
                if cancel.is_set():
                    return None
                received += len(chunk)
                if received > release.size:
                    break
                digest.update(chunk)
                output.write(chunk)
                if on_progress:
                    on_progress(received / release.size)
        if received != release.size or digest.hexdigest() != release.sha256:
            raise UpdateError("Файл скачался повреждённым. Попробуйте ещё раз.")
        os.replace(partial, target)
        return target
    except OSError as error:
        log.warning("Скачивание обновления: %s", error)
        if _certificate_failed(error):
            raise UpdateError(CERTIFICATE_MESSAGE) from error
        raise UpdateError(f"Не удалось скачать обновление: {error}") from error
    finally:
        try:
            partial.unlink(missing_ok=True)
        except OSError:
            log.warning("Не удалён %s", partial)


def install_command(installer: Path) -> list[str]:
    # /SILENT показывает только ход установки; сообщения об ошибках остаются видны.
    return [str(installer), "/SILENT", "/NORESTART", UPDATE_SWITCH]


def install(installer: Path) -> None:
    """Запускает установщик. После этого программу нужно сразу закрыть."""
    # Без сброса новая копия программы унаследовала бы служебные переменные старой.
    environment = dict(os.environ, PYINSTALLER_RESET_ENVIRONMENT="1")
    try:
        subprocess.Popen(
            install_command(installer), env=environment, close_fds=True,
            creationflags=getattr(subprocess, "DETACHED_PROCESS", 0),
        )
    except OSError as error:
        raise UpdateError(f"Не удалось запустить установщик: {error}") from error
