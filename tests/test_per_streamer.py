"""Отдельная подстройка по оценкам для каждого стримера."""

import tempfile
import unittest
from pathlib import Path

from streamix.core.database import Database, NewClip
from streamix.core.settings import Settings, SettingsManager
from streamix.detection.calibration import describe, load_calibrator


class PerStreamerTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.database = Database(self.folder / "library.db")
        self.addCleanup(self.database.close)
        self.number = 0

    def rate(self, streamer, count, signal):
        """count ответов: «Да» там, где сигнал signal сильный."""
        for index in range(count):
            self.number += 1
            liked = index % 2 == 0
            clip_id = self.database.add_clip(NewClip(
                streamer=streamer, title=f"c{self.number}",
                file_path=str(self.folder / f"{self.number}.mp4"), thumbnail_path=None,
                stream_date="2026-12-03", duration=20.0, size_bytes=1, score=80,
                event_start=0.0, event_end=5.0, preset_name="p", banner_info=None,
                features={signal: 1.0 if liked else 0.0},
            ))
            self.database.set_feedback(clip_id, liked)

    def test_answers_are_separated(self):
        self.rate("Sasavot", 4, "voice_max")
        self.rate("avice", 2, "voice_max")
        self.assertEqual(len(self.database.answers()), 6)
        self.assertEqual(len(self.database.answers("sasavot")), 4)
        self.assertEqual(self.database.answers("nobody"), [])

    def test_own_setting_only_with_enough_answers_and_when_enabled(self):
        self.rate("sasavot", 40, "voice_max")
        self.rate("avice", 10, "chat_laugh_max")
        self.assertEqual(load_calibrator(self.database, "sasavot", True).answers, 40)
        self.assertEqual(load_calibrator(self.database, "sasavot", False).answers, 50)
        self.assertEqual(load_calibrator(self.database, "avice", True).answers, 50)
        self.assertIn("своя настройка", describe(self.database, "sasavot"))
        self.assertIn("10 из 30", describe(self.database, "avice"))
        self.assertNotIn("своя", describe(self.database))

    def test_switch_is_off_by_default_and_remembered(self):
        self.assertFalse(Settings().per_streamer)
        path = self.folder / "settings.json"
        SettingsManager(path).update(per_streamer=True)
        self.assertTrue(SettingsManager(path).current.per_streamer)


if __name__ == "__main__":
    unittest.main()
