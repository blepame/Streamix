"""Расшифровка речи. Сеть и настоящая модель не используются."""

import hashlib
import importlib.util
import io
import json
import tempfile
import threading
import time
import unittest
import zipfile
from pathlib import Path
from unittest import mock

import numpy as np

from streamix.analysis import speech
from streamix.core.database import Database, NewClip
from streamix.core.settings import Settings, SettingsManager
from streamix.report import build_report

HAS_QT = importlib.util.find_spec("PySide6") is not None
DATA = {"a.bin": b"a" * 5000, "b.txt": b"b" * 10}
FILES = {name: (len(d), hashlib.sha256(d).hexdigest()) for name, d in DATA.items()}


def opener(url):
    return io.BytesIO(DATA[url.rsplit("/", 1)[1]])


class Base(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def database(self):
        database = Database(self.folder / "library.db")
        self.addCleanup(database.close)
        return database

    def add(self, database, name="clip", banner=None):
        path = self.folder / f"{name}.mp4"
        path.write_bytes(b"x")
        return database.add_clip(NewClip(
            streamer="Sasavot", title=name, file_path=str(path), stream_date="2026-12-03",
            duration=20.0, size_bytes=1, score=80, event_start=0.0, event_end=5.0,
            banner_info=banner,
        ))


class SpeechTest(Base):
    def test_model_is_verified(self):
        target = self.folder / "model"
        with mock.patch.object(speech, "FILES", FILES), \
                mock.patch.object(speech, "TOTAL_BYTES", 5010):
            parts = []
            self.assertFalse(speech.is_ready(target))
            self.assertTrue(speech.download(target, threading.Event(), parts.append, opener))
            self.assertTrue(speech.is_ready(target))
            self.assertEqual(parts[-1], 1.0)
            (target / "a.bin").unlink()
            with self.assertRaises(speech.SpeechError):
                speech.download(target, threading.Event(), opener=lambda u: io.BytesIO(b"z" * 5000))
            self.assertEqual([f.name for f in target.iterdir()], ["b.txt"])
            cancel = threading.Event()
            cancel.set()
            self.assertFalse(speech.download(target, cancel, opener=opener))

    def test_text_is_stored_and_reported_only_when_enabled(self):
        database = self.database()
        first, second = self.add(database, "one"), self.add(database, "two")
        self.assertEqual([r["id"] for r in database.pending_transcripts()], [second, first])
        database.set_transcript(first, "привет sasavot")
        database.set_transcript(second, "")
        self.assertEqual(database.pending_transcripts(), [])

        for enabled in (False, True):
            target = self.folder / f"{enabled}.zip"
            build_report(database, Settings(speech_text=enabled), self.folder / "no.log", target,
                         user_name="user")
            clips = json.loads(zipfile.ZipFile(target).read("ratings.json"))["clips"]
            expected = ["привет <имя>", ""] if enabled else [None, None]
            self.assertEqual([c.get("transcript") for c in clips], expected)


@unittest.skipUnless(HAS_QT, "PySide6 не установлен")
class ServiceTest(Base):
    def test_clip_with_speech_still_opens(self):
        """Текст речи в подсказке не должен попадать в путь к файлу."""
        from PySide6.QtWidgets import QApplication

        from streamix.ui.main_window import MainWindow

        QApplication.instance() or QApplication([])
        database = self.database()
        clip_id = self.add(database)
        database.set_transcript(clip_id, "что он сделал? вот это да / нет")
        window = MainWindow(SettingsManager(self.folder / "settings.json"), database)
        self.addCleanup(window.close)
        page = window.library_page
        page.refresh()
        page.table.selectRow(0)
        self.assertIn("что он сделал", page.table.item(0, 0).toolTip())
        self.assertEqual(page._selected(), (clip_id, self.folder / "clip.mp4"))

    def test_clips_are_transcribed_while_enabled(self):
        from PySide6.QtWidgets import QApplication

        from streamix.ui import speech as service_module

        app = QApplication.instance() or QApplication([])
        database = self.database()
        self.add(database)
        self.assertFalse(Settings().speech_text)

        class Fake:
            def __init__(self, folder):
                pass

            def text(self, audio):
                return "распознано"

        service = service_module.SpeechService(
            database.path, SettingsManager(self.folder / "settings.json")
        )
        self.addCleanup(service.shutdown)
        with mock.patch.object(speech, "is_ready", lambda folder: True), \
                mock.patch.object(speech, "Transcriber", Fake), \
                mock.patch.object(speech, "read_audio", lambda *args: np.zeros(16000)), \
                mock.patch.object(service_module, "find_tool", lambda *args: "ffmpeg"):
            service.set_enabled(True)
            started = time.time()
            while database.pending_transcripts():
                self.assertLess(time.time() - started, 20)
                app.processEvents()
                time.sleep(0.02)
            service.shutdown()
        self.assertEqual(database.report_rows()[0]["transcript"], "распознано")


if __name__ == "__main__":
    unittest.main()
