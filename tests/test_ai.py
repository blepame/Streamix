"""Оценка ИИ и формула «Смех в чате». Сеть не используется."""

import importlib.util
import io
import json
import os
import subprocess
import tempfile
import threading
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

from streamix.analysis import gemini
from streamix.core.database import Database, NewClip
from streamix.core.environment import find_tool
from streamix.core.settings import Settings, SettingsManager
from streamix.detection.formula import chat_score
from streamix.media.probe import probe

HAS_QT = importlib.util.find_spec("PySide6") is not None
KEY = "test-key-not-real"


def answer(text: str):
    body = {"candidates": [{"content": {"parts": [{"text": text}]}}]}
    return io.BytesIO(json.dumps(body).encode("utf-8"))


def failing(code: int, detail: str = ""):
    def opener(request):
        raise urllib.error.HTTPError(request.full_url, code, "x", {}, io.BytesIO(detail.encode()))
    return opener


def clip(root: Path, name: str, score: int = 90) -> NewClip:
    path = root / f"{name}.mp4"
    path.write_bytes(b"video")
    return NewClip("streamer", name, str(path), "2026-12-04", 20, 5, score, 0, 1,
                   chat=[[1.0, "@someone ахах https://example.com/x"]])


class FormulaTest(unittest.TestCase):
    def test_chat_laughter_moves_the_score(self):
        self.assertEqual(chat_score(100, {}), 60)
        self.assertEqual(chat_score(100, {"chat_laugh_max": 1.0}), 100)
        self.assertEqual(chat_score(80, {"chat_laugh_max": 0.5}), 68)
        self.assertEqual(Settings(scoring_mode="chat").normalized().scoring_mode, "chat")


class GeminiTest(unittest.TestCase):
    def test_key_stays_out_of_address_and_text_is_cleaned(self):
        seen = []

        def opener(request):
            seen.append(request)
            return answer('{"score": 140}')

        chat = [[1.0, "@someone смотри https://example.com/x +380 99 123 45 67"]]
        self.assertEqual(gemini.score_clip(KEY, b"v", chat, opener), 100)
        request = seen[0]
        self.assertNotIn(KEY, request.full_url)
        self.assertEqual(request.get_header("X-goog-api-key"), KEY)
        sent = request.data.decode("utf-8")
        text = json.loads(sent)["contents"][0]["parts"][1]["text"]
        for private in ("someone", "example.com", "123 45", KEY):
            self.assertNotIn(private, text)

    def test_failures_are_told_apart(self):
        for opener, kind in (
            (failing(429), gemini.AiLimit),
            (failing(503), gemini.AiBusy),
            (failing(400, "API_KEY_INVALID"), gemini.AiKeyError),
            (failing(400, "bad video"), gemini.AiError),
            (lambda r: answer("не JSON"), gemini.AiError),
        ):
            with self.assertRaises(kind) as caught:
                gemini.score_clip(KEY, b"v", [], opener)
            self.assertNotIn(KEY, str(caught.exception))

    @unittest.skipUnless(os.name == "nt", "шифрование Windows")
    def test_key_is_stored_encrypted(self):
        with tempfile.TemporaryDirectory() as folder, mock.patch.dict(os.environ, clear=False):
            os.environ.pop("GEMINI_API_KEY", None)
            root = Path(folder)
            gemini.save_key(root, f"  {KEY} ")
            self.assertNotIn(KEY.encode(), (root / gemini.KEY_FILE).read_bytes())
            self.assertEqual(gemini.load_key(root), KEY)
            gemini.save_key(root, "")
            self.assertEqual(gemini.load_key(root), "")


class DatabaseTest(unittest.TestCase):
    def test_only_new_clips_wait_and_score_is_averaged_once(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            database = Database(root / "db.sqlite")
            number = database.add_clip(clip(root, "one", 90))
            self.assertEqual(database.pending_ai(""), [])
            self.assertEqual(database.pending_ai("2999-01-01 00:00:00"), [])
            self.assertEqual(len(database.pending_ai("2000-01-01 00:00:00")), 1)
            for _ in range(2):  # повтор не усредняет уже усреднённое
                database.set_ai_score(number, 20)
                row = database.get_clip(number)
                self.assertEqual((row["score"], row["base_score"], row["ai_score"]), (55, 90, 20))
                self.assertEqual(row["category"], "normal")
            self.assertEqual(database.pending_ai("2000-01-01 00:00:00"), [])
            database.close()


@unittest.skipUnless(HAS_QT and find_tool("ffmpeg"), "нужны PySide6 и FFmpeg")
class ServiceTest(unittest.TestCase):
    def setUp(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        self.app = QApplication.instance() or QApplication([])
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.settings = SettingsManager(self.root / "settings.json")
        self.database = Database(self.root / "library.db")
        self.addCleanup(self.database.close)
        patch = mock.patch.object(gemini, "load_key", lambda folder: KEY)
        patch.start()
        self.addCleanup(patch.stop)

    def test_service_scores_and_keeps_program_score_on_failure(self):
        from streamix.ui.ai_review import AiService, LIMIT_SECONDS

        self.settings.update(ai_review=True, ai_since="2000-01-01 00:00:00")
        number = self.database.add_clip(clip(self.root, "one", 90))
        service = AiService(self.database.path, self.settings)
        service._enabled.set()
        statuses = []
        service.status.connect(statuses.append)

        def limit(*args):
            raise gemini.AiLimit("Лимит запросов к ИИ исчерпан, попробую позже.")

        with mock.patch.object(service, "_small_video", lambda row: b"v"):
            with mock.patch.object(gemini, "score_clip", limit):
                self.assertEqual(service.step(), LIMIT_SECONDS)
            self.assertEqual(self.database.get_clip(number)["score"], 90)
            with mock.patch.object(gemini, "score_clip", lambda *a: 30):
                service.step()
        self.assertEqual(self.database.get_clip(number)["score"], 60)
        self.assertIn("Лимит", " ".join(statuses))

    def test_ai_sees_the_uncut_source_when_it_exists(self):
        from streamix.ui.ai_review import AiService

        ffmpeg = find_tool("ffmpeg")

        def video(name, size, seconds):
            path = self.root / name
            subprocess.run([ffmpeg, "-v", "error", "-f", "lavfi", "-i",
                            f"color=size={size}:rate=10", "-f", "lavfi", "-i", "sine",
                            "-t", str(seconds), "-c:v", "libx264", "-pix_fmt", "yuv420p",
                            "-c:a", "aac", str(path)], check=True)
            return path

        def probed(data):
            path = self.root / "got.mp4"
            path.write_bytes(data)
            info = probe(find_tool("ffprobe"), path)
            return info.width, info.height, round(info.duration)

        made = video("clip.mp4", "720x1280", 2)
        service = AiService(self.database.path, self.settings)
        for source in ("source.mp4", "source.ts"):
            row = {"id": 1, "file_path": str(made), "source_start": 1.0, "source_duration": 3.0,
                   "source_path": str(video(source, "1280x720", 6))}
            self.assertEqual(probed(service._small_video(row)), (640, 360, 3))
        for missing in (None, str(self.root / "gone.ts")):
            row["source_path"] = missing
            self.assertEqual(probed(service._small_video(row)), (360, 640, 2))
        from streamix.media.ts import repack

        long = video("long.ts", "640x360", 20)
        short = repack(ffmpeg, long, self.root / "short.mp4", 5, threading.Event(), until=5)
        self.assertLess(probe(find_tool("ffprobe"), short).duration, 8)
        broken = self.root / "broken.ts"
        broken.write_bytes(b"x")
        row["source_path"] = str(broken)
        self.assertEqual(probed(service._small_video(row)), (360, 640, 2))

    def test_library_can_hide_clips_below_threshold(self):
        from streamix.clips.presets import PresetManager
        from streamix.ui.pages.library import LibraryPage

        self.settings.update(interest_threshold=65)
        low = self.database.add_clip(clip(self.root, "low", 30))
        liked = self.database.add_clip(clip(self.root, "liked", 20))
        self.database.add_clip(clip(self.root, "high", 90))
        self.database.set_feedback(liked, True)
        manager = PresetManager(self.root / "presets.json")
        page = LibraryPage(self.database, self.settings, manager)
        page.refresh()
        self.assertEqual(page.grid.count(), 3)
        page.hide_low.setChecked(True)
        self.assertEqual(page.grid.count(), 2)
        self.assertIn("Скрыто ниже порога 65: 1", page.stats.text())
        self.assertTrue(self.settings.current.hide_low)
        self.assertIsNotNone(self.database.get_clip(low))
        page.hide_low.setChecked(False)
        self.assertEqual(page.grid.count(), 3)

    def test_enabling_needs_consent(self):
        from PySide6.QtWidgets import QMessageBox
        from streamix.ui.pages.settings import SettingsPage

        page = SettingsPage(self.settings, self.database, lambda: False)
        changes = []
        page.ai_changed.connect(changes.append)
        buttons = QMessageBox.StandardButton
        with mock.patch.object(QMessageBox, "question", lambda *a, **k: buttons.No):
            page.ai_box.click()
        self.assertFalse(page.ai_box.isChecked())
        self.assertFalse(self.settings.current.ai_review)
        with mock.patch.object(QMessageBox, "question", lambda *a, **k: buttons.Yes):
            page.ai_box.click()
        self.assertTrue(self.settings.current.ai_review)
        self.assertTrue(self.settings.current.ai_since)
        page.save()  # обычное сохранение настроек не сбрасывает согласие
        self.assertTrue(self.settings.current.ai_review)
        page.ai_box.click()
        self.assertEqual((self.settings.current.ai_since, changes), ("", [True, False]))


if __name__ == "__main__":
    unittest.main()
