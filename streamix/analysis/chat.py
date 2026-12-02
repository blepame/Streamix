"""Реакция чата: смех, всплеск активности, эмоции.

Везде считаются разные люди, а не сообщения: один спамер или бот не создаёт событие.
"""

import re
from collections.abc import Iterable
from dataclasses import dataclass

import numpy as np

from streamix.analysis import HOP
from streamix.analysis.baseline import ramp, rolling_median

WINDOW_SECONDS = 8.0
DELAY_SECONDS = 5.0  # зрители пишут позже события: задержка эфира и набор текста
BOTS = {"nightbot", "streamelements", "moobot", "streamlabs", "fossabot", "wizebot"}

LAUGH_WORDS = re.compile(
    r"(?<!\w)(?:лол\w*|кек\w*|ору+|орун\w*|ржу\w*|ржака|угар\w*|lol|lmao|xd+|"
    r"kekw?|lul[w]?|omegalul|icant)(?!\w)"
)
LAUGH_SYLLABLES = re.compile(r"(?:ха|хи|хе|ах|пх|хп|ha|ah|xa|ax){2,}")
MASH_LETTERS = set("хазвыфпщшджэъ")
REACTIONS = re.compile(
    r"^(?:ч+т+о+|ш+о+|к+а+к+|не+т+|да+|а+|о+|ого+|вау+|wtf|omg|"
    r"пиздец|бля+\w*|еба+\w*|жесть|имба|легенд\w*|pog\w*|monka\w*)[?!.)]*$"
)


@dataclass(frozen=True)
class ChatMessage:
    time: float  # секунды от начала записи
    user: str
    text: str


def is_laugh(text: str) -> bool:
    """Смех словами, слогами или «ударами по клавиатуре» вроде «хазвыавзхавх»."""
    lowered = text.lower()
    if LAUGH_WORDS.search(lowered) or ")))" in lowered:
        return True
    for word in re.findall(r"[a-zа-яё]+", lowered):
        if len(word) < 4:
            continue
        syllables = LAUGH_SYLLABLES.search(word)
        if syllables and len(syllables.group()) >= max(4, 0.6 * len(word)):
            return True
        if len(word) >= 5 and word.count("х") >= 2:
            mash = sum(letter in MASH_LETTERS for letter in word) / len(word)
            core = (word.count("х") + word.count("а")) / len(word)
            if mash >= 0.85 and core >= 0.4:
                return True
    return False


def is_reaction(text: str) -> bool:
    """Короткий эмоциональный отклик или крик капсом."""
    stripped = text.strip()
    if REACTIONS.match(stripped.lower()):
        return True
    letters = [c for c in stripped if c.isalpha()]
    return 3 <= len(letters) <= 60 and sum(c.isupper() for c in letters) / len(letters) > 0.8


def chat_signals(messages: Iterable[ChatMessage], duration: float) -> dict[str, np.ndarray]:
    """Сигналы 0..1 на общей сетке, сдвинутые назад на задержку реакции."""
    length = int(np.ceil(duration / HOP))
    active = [set() for _ in range(length)]
    laughing = [set() for _ in range(length)]
    reacting = [set() for _ in range(length)]
    span = int(WINDOW_SECONDS / HOP)
    for message in messages:
        user = message.user.lower()
        if user in BOTS or message.text.startswith("!"):
            continue
        first = max(int((message.time - DELAY_SECONDS) / HOP), 0)
        laugh, reaction = is_laugh(message.text), is_reaction(message.text)
        # Сообщение учитывается во всех окнах длиной WINDOW_SECONDS, куда попадает.
        for index in range(max(first - span + 1, 0), min(first + 1, length)):
            active[index].add(user)
            if laugh:
                laughing[index].add(user)
            if reaction:
                reacting[index].add(user)
    if not length:
        empty = np.zeros(0)
        return {"chat_laugh": empty, "chat_activity": empty, "chat_reaction": empty}
    count = np.array([len(users) for users in active], dtype=float)
    base = rolling_median(count, seconds=300)

    def share_signal(groups: list[set]) -> np.ndarray:
        people = np.array([len(users) for users in groups], dtype=float)
        # Сверх того, что этот чат пишет обычно; на маленьком канале хватает двух человек,
        # на большом нужно заметно больше. Один человек сигнала не даёт никогда.
        excess = people - rolling_median(people, seconds=300)
        needed = np.maximum(2.9, 1.5 + 0.35 * base)
        share = people / np.maximum(count, 1)
        return ramp(excess, 1.0, needed) * ramp(share, 0.12, 0.45) * (people >= 2)

    return {
        "chat_laugh": share_signal(laughing),
        "chat_activity": ramp(count, base + np.maximum(2, base * 0.5), base * 2 + 4),
        "chat_reaction": share_signal(reacting),
    }
