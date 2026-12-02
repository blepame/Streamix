import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from streamix.core.database import MIGRATIONS, Database, NewClip
from streamix.core.environment import find_tool, format_size, free_space_bytes
from streamix.core.settings import SettingsManager
from streamix.core.twitch_url import parse_channel
from streamix.detection.calibration import Answer, Calibrator, usable
from streamix.detection.events import Event


class TemporaryDirectoryTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)


class SettingsTest(TemporaryDirectoryTest):
    def test_persist_between_runs(self):
        path = self.folder / "settings.json"
        SettingsManager(path).update(library_root=r"D:\Клипы", interest_threshold=55)
        loaded = SettingsManager(path).current
        self.assertEqual(loaded.library_root, r"D:\Клипы")
        self.assertEqual(loaded.interest_threshold, 55)

    def test_bad_values_are_fixed(self):
        path = self.folder / "settings.json"
        path.write_text(json.dumps({
            "interest_threshold": 999, "clip_min_seconds": 40, "clip_max_seconds": 10,
            "encoder": "magic", "library_root": 5, "unknown": 1,
        }), encoding="utf-8")
        loaded = SettingsManager(path).current
        self.assertEqual(loaded.interest_threshold, 100)
        self.assertEqual(loaded.clip_max_seconds, 40)
        self.assertEqual(loaded.encoder, "auto")
        self.assertEqual(loaded.library_root, "")

    def test_corrupted_file_is_backed_up(self):
        path = self.folder / "settings.json"
        path.write_text("{broken", encoding="utf-8")
        with self.assertLogs("streamix.core.settings", "WARNING"):
            loaded = SettingsManager(path).current
        self.assertEqual(loaded.interest_threshold, 40)
        self.assertTrue((self.folder / "settings.broken.json").exists())


class DatabaseTest(TemporaryDirectoryTest):
    def clip(self, **changes):
        values = dict(
            streamer="Sky", title="Sky_001", file_path="a.mp4", stream_date="2026-12-01",
            duration=24.0, size_bytes=100, score=80, event_start=10.0, event_end=20.0,
        )
        return NewClip(**(values | changes))

    def open(self):
        database = Database(self.folder / "library.db")
        self.addCleanup(database.close)
        return database

    def test_clips_survive_reopen(self):
        first = self.open()
        first.add_clip(self.clip())
        first.add_clip(self.clip(streamer="sky", file_path="b.mp4", score=40))
        first.close()
        second = self.open()
        self.assertEqual(second.clip_count(), 2)
        newest, oldest = second.recent_clips()
        self.assertEqual((newest["category"], oldest["category"]), ("normal", "high"))
        self.assertEqual(newest["streamer"], "Sky")

    def test_invalid_clip_is_rolled_back(self):
        database = self.open()
        with self.assertRaises(sqlite3.IntegrityError):
            database.add_clip(self.clip(score=101))
        self.assertEqual(database.clip_count(), 0)


class FeedbackTest(TemporaryDirectoryTest):
    clip = DatabaseTest.clip
    open = DatabaseTest.open

    def test_old_database_is_upgraded_and_keeps_clips(self):
        path = self.folder / "library.db"
        old = sqlite3.connect(path)
        old.executescript(MIGRATIONS[0] + "PRAGMA user_version = 1;")
        old.execute("INSERT INTO streamers(name) VALUES ('Sky')")
        old.execute(
            "INSERT INTO clips(streamer_id, title, file_path, stream_date, duration, size_bytes,"
            " score, category, event_start, event_end)"
            " VALUES (1, 'a', 'a.mp4', '2026-12-01', 20, 1, 90, 'high', 1, 2)"
        )
        old.commit()
        old.close()
        database = self.open()
        self.assertEqual((database.schema_version, database.clip_count()), (len(MIGRATIONS), 1))
        self.assertEqual(database.feedback(1), (None, ()))

    def test_answer_is_saved_and_can_change(self):
        database = self.open()
        clip_id = database.add_clip(self.clip(features={"laugh_max": 1.0}))
        database.set_feedback(clip_id, True)
        database.set_feedback(clip_id, False, ("silent", "cut_start"))
        self.assertEqual(database.feedback(clip_id), (False, ("silent", "cut_start")))
        (answer,) = database.answers()
        self.assertEqual((answer.features, answer.liked), ({"laugh_max": 1.0}, False))


class CalibrationTest(unittest.TestCase):
    def answers(self, count, informative=True):
        result = []
        for i in range(count):
            liked = i % 2 == 0
            laugh = float(liked) if informative else float((i // 2) % 2)
            result.append(Answer({"laugh_max": laugh, "voice_max": 1.0}, liked))
        return result

    def events(self):
        return [Event(0, 1, 0, 90, (), {"laugh_max": value, "voice_max": 1.0}) for value in (0, 1)]

    def test_learns_from_answers(self):
        boring, funny = Calibrator(self.answers(60)).apply(self.events())
        self.assertLess(boring.score, 75)
        self.assertGreater(funny.score, boring.score + 15)

    def test_changes_nothing_without_enough_or_useful_answers(self):
        for answers in (self.answers(10), self.answers(60, informative=False)):
            self.assertEqual(
                [e.score for e in Calibrator(answers).apply(self.events())], [90, 90]
            )

    def test_editing_complaints_do_not_teach_content(self):
        answers = [Answer({"laugh_max": 1.0}, False, ("cut_start",)),
                   Answer({"laugh_max": 1.0}, False, ("cut_start", "not_funny")),
                   Answer({}, True)]
        self.assertEqual(len(usable(answers)), 1)


class TwitchUrlTest(unittest.TestCase):
    def test_valid(self):
        for text in ("https://www.twitch.tv/Some_Name", "twitch.tv/some_name/",
                     "https://m.twitch.tv/some_name?x=1"):
            self.assertEqual(parse_channel(text), "some_name", text)

    def test_invalid(self):
        for text in ("", "some_name", "https://youtube.com/some_name",
                     "https://twitch.tv/videos/123", "https://twitch.tv/directory",
                     "https://twitch.tv.example.com/name", "http://[broken"):
            self.assertIsNone(parse_channel(text), text)


class EnvironmentTest(TemporaryDirectoryTest):
    def test_free_space_for_missing_folder(self):
        self.assertGreater(free_space_bytes(str(self.folder / "not" / "yet")), 0)
        self.assertIsNone(free_space_bytes(""))

    def test_installed_ffmpeg_is_preferred(self):
        newest = self.folder / "ffmpeg/ffmpeg-9.1-essentials_build/bin"
        newest.mkdir(parents=True)
        (newest / "ffmpeg.exe").write_bytes(b"x")
        with mock.patch.object(sys, "frozen", True, create=True),                 mock.patch.object(sys, "executable", str(self.folder / "Streamix.exe")):
            self.assertEqual(Path(find_tool("ffmpeg")).parent, newest)
        self.assertNotEqual(find_tool("ffmpeg") and Path(find_tool("ffmpeg")).parent, newest)

    def test_ffmpeg_is_found_from_any_upper_folder(self):
        tools = self.folder / "Streamix/ffmpeg/ffmpeg-9.1-essentials_build/bin"
        tools.mkdir(parents=True)
        (tools / "ffmpeg.exe").write_bytes(b"x")
        for chosen in (tools, tools.parent, tools.parent.parent, tools.parent.parent.parent):
            self.assertEqual(Path(find_tool("ffmpeg", str(chosen))).parent, tools, chosen)

    def test_wrong_ffmpeg_folder_falls_back_to_path(self):
        self.assertEqual(find_tool("ffmpeg", str(self.folder)), find_tool("ffmpeg"))

    def test_format_size(self):
        self.assertEqual(format_size(512), "512 Б")
        self.assertEqual(format_size(19_293_798), "18.4 МБ")


if __name__ == "__main__":
    unittest.main()
