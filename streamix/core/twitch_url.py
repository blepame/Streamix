"""Разбор ссылки на Twitch-канал (без обращения к сети)."""

import re
from urllib.parse import urlsplit

LOGIN = re.compile(r"[A-Za-z0-9_]{3,25}")
HOSTS = {"twitch.tv", "www.twitch.tv", "m.twitch.tv"}
# Разделы сайта, которые не являются каналами.
RESERVED = {"directory", "videos", "settings", "downloads", "search", "subscriptions"}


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
