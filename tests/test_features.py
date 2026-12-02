"""Ручная нарезка, подрезка в редакторе и отчёт."""

import importlib.util
import json
import os
import tempfile
import time
import unittest
import zipfile
from pathlib import Path

from streamix.core.database import Database, NewClip
from streamix.core.settings import Settings
from streamix.detection.events import reasons_from_features
from streamix.report import build_report, scrub

HAS_QT = importlib.util.find_spec("PySide6") is not None


class ReportTest(unittest.TestCase):
    def test_no_personal_data(self):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            database = Database(base / "db.sqlite")
            clip_id = database.add_clip(NewClip(
                streamer="SecretStreamer", title="SecretStreamer_001",
                file_path=r"C:\Users\Ivan Petrov\clips\a.mp4", stream_date="2026-12-01",
                duration=20, size_bytes=1, score=80, event_start=1, event_end=2,
                features={"laugh_max": 0.5}, source_path=r"D:\video\raw.ts",
            ))
            database.set_feedback(clip_id, False, ("talk",))
            log = base / "app.log"
            log.write_text(
                "error: C:\\Users\\Ivan Petrov\\my clips\\x.ts missing\n"
                "FFmpeg: \"D:/video/SecretStreamer.mp4\" broken\n"
                "https://usher.ttvnw.net/api?token=abc123 for secretstreamer\n"
                "twitch.tv/other_channel ivan@example.com Ivan Petrov\n",
                encoding="utf-8",
            )
            target = base / "report.zip"
            count = build_report(database, Settings(library_root=r"D:\Private"), log, target,
                                 user_name="Ivan Petrov")
            database.close()
            self.assertEqual(count, 1)
            with zipfile.ZipFile(target) as archive:
                text = "".join(archive.read(n).decode("utf-8") for n in archive.namelist())
                ratings = json.loads(archive.read("ratings.json"))
        for secret in ("SecretStreamer", "Ivan", "Petrov", "token", "abc123", "other_channel",
                       "example.com", "Private", "video", "C:"):
            self.assertNotIn(secret.lower(), text.lower(), secret)
        (clip,) = ratings["clips"]
        self.assertEqual((clip["liked"], clip["reasons"], clip["features"]),
                         (False, ["talk"], {"laugh_max": 0.5}))
        self.assertIn("missing", scrub("C:\\a\\b.ts\nfile missing", []))


@unittest.skipUnless(HAS_QT, "PySide6 не установлен")
class TrimTest(unittest.TestCase):
    def test_bounds(self):
        from streamix.ui.editor import trimmed

        self.assertEqual(trimmed(10, 20, -4, 3, 100), (6, 27))
        self.assertEqual(trimmed(10, 20, 5, -5, 100), (15, 10))
        self.assertEqual(trimmed(2, 20, -60, 60, 25), (0, 25))   # за края файла не выйти
        self.assertEqual(trimmed(10, 20, 100, -100, 100), (97, 3))  # не короче минимума

    @unittest.skipUnless(os.name == "nt", "только Windows")
    def test_hotkey_reaches_callback(self):
        import ctypes
        from ctypes import wintypes

        from PySide6.QtWidgets import QApplication, QWidget

        from streamix.ui import hotkey

        app = QApplication.instance() or QApplication([])
        window = QWidget()
        pressed = []
        key = hotkey.GlobalHotkey(lambda: pressed.append(1))
        message = wintypes.MSG(message=0x0312, wParam=hotkey._ID)
        self.assertEqual(key.nativeEventFilter(b"windows_generic_MSG",
                                               ctypes.addressof(message)), (True, 0))
        self.assertEqual(pressed, [1])
        if os.environ.get("QT_QPA_PLATFORM") != "offscreen" and key.register(int(window.winId())):
            key.unregister()


class ManualReasonTest(unittest.TestCase):
    def test_label(self):
        self.assertEqual(reasons_from_features({"manual_max": 1.0}), ["вырезан вручную"])
