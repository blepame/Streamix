"""Получение прямой трансляции через Streamlink. Авторизация и ограничения не обходятся."""

import logging

log = logging.getLogger(__name__)


class TwitchError(Exception):
    """Сообщение, понятное пользователю."""


def open_stream(channel: str):
    """Открытый поток канала (объект с read и close) в лучшем качестве."""
    try:
        from streamlink import Streamlink
        from streamlink.exceptions import StreamlinkError
    except ImportError as error:
        raise TwitchError("Не установлена библиотека Streamlink.") from error
    try:
        session = Streamlink()
        session.set_option("stream-timeout", 60)
        streams = session.streams(f"https://www.twitch.tv/{channel}")
        if not streams:
            raise TwitchError(
                f"Трансляция «{channel}» неактивна или недоступна. "
                "Проверьте ссылку или повторите попытку позже."
            )
        return streams["best"].open()
    except StreamlinkError as error:
        log.warning("Streamlink: %s", error)
        raise TwitchError(
            f"Не удалось получить трансляцию. Проверьте соединение и повторите. ({error})"
        ) from error
