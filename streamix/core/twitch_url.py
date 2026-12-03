"""Разбор ссылки на Twitch-канал (без обращения к сети)."""

import re
from urllib.parse import urlsplit

LOGIN = re.compile(r"[A-Za-z0-9_]{3,25}")
HOSTS = {"twitch.tv", "www.twitch.tv", "m.twitch.tv"}
# Разделы сайта, которые не являются каналами.
RESERVED = {"directory", "videos", "settings", "downloads", "search", "subscriptions"}
MAX_STREAMS = 10  # столько эфиров можно анализировать одновременно


def parse_channel(text: str) -> str | None:
    """Логин канала из ссылки вида https://www.twitch.tv/name, иначе None."""
    text = text.strip()
    if not text:
        return None
    if "://" not in text:
        text = "https://" + text
    try:
        parts = urlsplit(text)
        host = (parts.hostname or "").lower()
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or host not in HOSTS:
        return None
    segments = [segment for segment in parts.path.split("/") if segment]
    if len(segments) != 1:
        return None
    login = segments[0]
    if not LOGIN.fullmatch(login) or login.lower() in RESERVED:
        return None
    return login.lower()


def parse_channels(texts: list[str]) -> tuple[list[tuple[int, str]], str]:
    """([(номер поля, канал)], причина отказа). Пустые поля пропускаются."""
    found: list[tuple[int, str]] = []
    for number, text in enumerate(texts):
        if not text.strip():
            continue
        channel = parse_channel(text)
        where = f"Поле {number + 1}: " if len(texts) > 1 else ""
        if not channel:
            return [], f"{where}это не похоже на ссылку на Twitch-канал."
        if any(channel == other for _, other in found):
            return [], f"{where}канал {channel} уже добавлен."
        found.append((number, channel))
    if len(found) > MAX_STREAMS:
        return [], f"Одновременно можно анализировать не больше {MAX_STREAMS} эфиров."
    return found, "" if found else "Вставьте ссылку на Twitch-канал."
