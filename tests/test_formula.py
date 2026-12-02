import json
import tempfile
import threading
import unittest
import zipfile
from pathlib import Path

import numpy as np

from streamix.analysis import HOP
from streamix.core.database import MIGRATIONS, Database, NewClip
from streamix.core.settings import Settings
from streamix.detection.events import Event, confirmed, plan_clips
from streamix.detection.formula import clip_metrics, new_score, rescore
from streamix.report import build_report


class FormulaTest(unittest.TestCase):
    def series(self, motion=20.0, speech=0.9, raised=0.8):
        length = int(120 / HOP)
        return (np.full(length, -20.0), np.full(length, raised), np.full(length, speech),
                np.full(length, motion))

    def event(self, reasons=(), **features):
        return Event(50, 53, 51, 30, reasons, features)

    def test_metrics(self):
        metrics = clip_metrics(10, 30, *self.series(motion=12))
        self.assertEqual((metrics["motion"], metrics["raised"], metrics["speech"]), (12.0, 1.0, 1.0))
        self.assertEqual(clip_metrics(500, 510, *self.series())["motion"], 0.0)

    def test_moving_talk_counts_without_laughter(self):
        talk = self.event(("voice",), voice_mean=0.6)
        (live,) = rescore([talk], self.series(motion=18), 120)
        (still,) = rescore([talk], self.series(motion=3), 120)
        self.assertTrue(confirmed(live))
        self.assertFalse(confirmed(still))
        self.assertGreaterEqual(live.score, 40)
        self.assertLess(still.score, 40)
        self.assertEqual(len(plan_clips([live], np.zeros(0), 120, 40, 15, 30, 6, 4, True)), 1)
        self.assertEqual(plan_clips([still], np.zeros(0), 120, 40, 15, 30, 6, 4, True), [])

    def test_chat_laughter_counts_even_on_still_picture(self):
        laugh = self.event(("chat_laugh",), chat_laugh_max=1.0, voice_mean=0.3)
        (result,) = rescore([laugh], self.series(motion=2, speech=0), 120)
        self.assertTrue(confirmed(result))
        self.assertGreaterEqual(result.score, 40)

    def test_chat_spike_alone_gives_nothing(self):
        spike = self.event(("chat_activity",), chat_activity_max=1.0)
        (result,) = rescore([spike], self.series(motion=3, raised=0), 120)
        self.assertFalse(confirmed(result))
        self.assertEqual(new_score(spike.features, {"motion": 3}), 0)

    def test_unknown_mode_falls_back(self):
        self.assertEqual(Settings(scoring_mode="magic").normalized().scoring_mode, "classic")


class StorageTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def clip(self):
        return NewClip(
            streamer="SecretName", title="a", file_path="a.mp4", stream_date="2026-12-02",
            duration=20, size_bytes=1, score=50, event_start=1, event_end=2,
            metrics={"motion": 12.5, "mode": "new"},
            chat=[[1.5, "АХАХ"], [3.0, "secretname смотри https://x.test/abc"]],
        )

    def test_chat_goes_into_report_only_when_asked(self):
        database = Database(self.folder / "db.sqlite")
        self.addCleanup(database.close)
        database.add_clip(self.clip())
        for include in (False, True):
            target = self.folder / f"{include}.zip"
            build_report(database, Settings(), self.folder / "no.log", target,
                         user_name="nobody", include_chat=include)
            with zipfile.ZipFile(target) as archive:
                (entry,) = json.loads(archive.read("ratings.json"))["clips"]
            self.assertEqual(entry["metrics"]["motion"], 12.5)
            self.assertEqual("chat" in entry, include)
        self.assertEqual(entry["chat"][0], [1.5, "АХАХ"])
        self.assertNotIn("secretname", json.dumps(entry["chat"]).lower())
        self.assertNotIn("x.test", json.dumps(entry["chat"]))

    def test_old_database_gets_new_columns(self):
        import sqlite3

        path = self.folder / "old.db"
        old = sqlite3.connect(path)
        old.executescript("".join(MIGRATIONS[:3]) + "PRAGMA user_version = 3;")
        old.close()
        database = Database(path)
        self.addCleanup(database.close)
        database.add_clip(self.clip())
        self.assertEqual(json.loads(database.report_rows()[0]["chat"])[0][1], "АХАХ")
