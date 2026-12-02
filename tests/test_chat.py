import unittest

from streamix.analysis import HOP
from streamix.analysis.chat import ChatMessage, chat_signals, is_laugh, is_reaction
from streamix.detection.events import find_events


def messages(start, count, text, users=None):
    return [ChatMessage(start + i * 0.2, f"user{i % (users or count)}", text) for i in range(count)]


class TextTest(unittest.TestCase):
    def test_laughter(self):
        for text in ("хазвыавзхавх", "ХАХАХАХХАВЗА", "АХАХАХ", "хаха", "апхахпах", "ору",
                     "KEKW", "лол что", "ну ты даёшь )))", "hahaha"):
            self.assertTrue(is_laugh(text), text)

    def test_ordinary_text_is_not_laughter(self):
        for text in ("привет всем", "захват точки", "сахар", "запах", "завхоз пришел",
                     "как дела", "хорошо", "какая сборка?", "шахматы"):
            self.assertFalse(is_laugh(text), text)

    def test_reactions(self):
        for text in ("ЧТО", "НЕЕЕТ", "как?", "КАК ОН ЭТО СДЕЛАЛ"):
            self.assertTrue(is_reaction(text), text)
        self.assertFalse(is_reaction("как настроить прицел"))


class SignalTest(unittest.TestCase):
    def test_many_people_laughing_make_an_event_before_the_messages(self):
        calm = [ChatMessage(t, f"viewer{t % 7}", "норм") for t in range(0, 200, 4)]
        signals = chat_signals(calm + messages(105, 15, "АХАХАХ"), 200)
        (event,) = find_events(signals)
        self.assertGreaterEqual(event.score, 70)
        self.assertLess(event.start, 101)  # с поправкой на задержку чата
        self.assertGreater(event.end, 98)

    def test_one_spammer_or_bot_is_ignored(self):
        spam = messages(50, 100, "АХАХАХ", users=1)
        bot = [ChatMessage(60, "Nightbot", "АХАХАХ")] * 30
        signals = chat_signals(spam + bot, 120)
        self.assertEqual(max(values.max() for values in signals.values()), 0)

    def laughing_signal(self, per_second, laughers):
        calm = [ChatMessage(i / per_second, f"viewer{i % 200}", "норм")
                for i in range(int(200 * per_second))]
        laughs = [ChatMessage(105 + i * 0.5, f"funny{i}", "АХАХАХ") for i in range(laughers)]
        return chat_signals(calm + laughs, 200)["chat_laugh"].max()

    def test_small_chat_needs_few_people_and_big_chat_many(self):
        # Около 30 сообщений в минуту: двух-трёх смеющихся уже достаточно.
        self.assertGreaterEqual(self.laughing_signal(0.5, 3), 0.35)
        self.assertEqual(self.laughing_signal(0.5, 1), 0)
        # 300 сообщений в минуту: трое — это обычный шум.
        self.assertLess(self.laughing_signal(5, 3), 0.35)
        self.assertGreaterEqual(self.laughing_signal(5, 25), 0.35)

    def test_silent_chat(self):
        self.assertEqual(chat_signals([], 10)["chat_laugh"].max(), 0)
        self.assertEqual(len(chat_signals([], 10)["chat_laugh"]), int(10 / HOP))
