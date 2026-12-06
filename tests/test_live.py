"""Прямой эфир на имитации: поток из файла и поддельный чат. Сеть не используется."""

import io
import json
import socket
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path

import numpy as np

from streamix.analysis import HOP
from streamix.analysis.chat import ChatMessage
from streamix.clips.presets import Preset
from streamix.core.database import Database
from streamix.core.environment import find_tool
from streamix.core.settings import Settings
from streamix.detection.events import Event
from streamix.live import BUFFER_DIR, KEEP_SECONDS, MAX_BROKEN, ClipBudget, LiveSession
from streamix.media.probe import MediaError, probe
from streamix.sources.chat import ChatReader, parse_line
from streamix.sources.recorder import Segment

FFMPEG = find_tool("ffmpeg")
FFPROBE = find_tool("ffprobe")


class ChatSourceTest(unittest.TestCase):
    def test_parse(self):
        line = ":viewer!viewer@viewer.tmi.twitch.tv PRIVMSG #sky :АХАХ : да"
        self.assertEqual(parse_line(line), ("viewer", "АХАХ : да"))
        self.assertEqual(parse_line("@color=red " + line), ("viewer", "АХАХ : да"))
        self.assertIsNone(parse_line("PING :tmi.twitch.tv"))
        self.assertIsNone(parse_line(":tmi.twitch.tv 001 justinfan1 :Welcome"))

    def test_reads_and_answers_ping(self):
        server, client = socket.socketpair()
        self.addCleanup(server.close)
        reader = ChatReader("sky", connect=lambda: client)
        reader.start()
        self.addCleanup(reader.stop)
        server.settimeout(5)
        self.assertIn(b"JOIN #sky", server.recv(1000))
        # Сообщение разорвано посреди буквы, как это бывает в сети.
        data = "PING :x\r\n:a!a@a PRIVMSG #sky :привет\r\n".encode()
        server.sendall(data[:-5])
        server.sendall(data[-5:])
        self.assertEqual(server.recv(1000), b"PONG :x\r\n")
        deadline = time.time() + 5
        while not reader.total and time.time() < deadline:
            time.sleep(0.02)
        self.assertEqual([m.text for m in reader.messages()], ["привет"])


class ClipBudgetTest(unittest.TestCase):
    def test_constant_excitement_is_limited(self):
        budget = ClipBudget()
        taken = sum(budget.take(second) for second in range(0, 3600, 10))
        self.assertTrue(20 <= taken <= 23, taken)

    def test_quiet_time_does_not_accumulate_a_flood(self):
        budget = ClipBudget()
        self.assertEqual(sum(budget.take(7200) for _ in range(20)), 3)


class FakeChat:
    connected = True
    total = 0
    origin = 0.0

    def __init__(self, messages=()):
        self._messages = list(messages)
        self.stopped = False

    def start(self):
        pass

    def stop(self):
        self.stopped = True

    def messages(self, since=0.0):
        return [m for m in self._messages if m.time >= since]


@unittest.skipUnless(FFMPEG and FFPROBE, "нужны FFmpeg и FFprobe")
class LongStreamTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.session = LiveSession(
            "x", "x", "chan", Settings(library_root=str(self.folder)), Preset(),
            self.folder / "a.db", threading.Event(), lambda s: None, lambda c: None,
        )

    def segment(self, number):
        return Segment(self.folder / f"{number}.ts", number * 10.0, number * 10.0 + 10)

    def test_broken_segment_is_skipped_until_too_many(self):
        for number in range(MAX_BROKEN - 1):  # файлов нет: ffprobe их не прочитает
            self.session._analyze_safely(self.segment(number), None)
        self.assertEqual(len(self.session.history.loudness) * HOP, (MAX_BROKEN - 1) * 10)
        with self.assertRaises(MediaError):
            self.session._analyze_safely(self.segment(MAX_BROKEN), None)

    def test_old_segments_are_removed_once(self):
        segments = [self.segment(number) for number in range(40)]
        for segment in segments:
            segment.path.write_bytes(b"x")
        self.session._cleanup(segments, 400.0)
        left = [s for s in segments if s.path.exists()]
        self.assertEqual(left, segments[self.session._removed:])
        self.assertGreater(self.session._removed, 0)
        self.assertGreaterEqual(left[0].end, 400 - KEEP_SECONDS)


class LiveSessionTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def stream(self, loud: str) -> io.BytesIO:
        source = self.folder / "live.ts"
        subprocess.run([
            FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", "color=size=320x180:rate=10",
            "-f", "lavfi", "-i", f"aevalsrc=sin(2*PI*800*t)*if({loud}\\,0.8\\,0.03):s=48000",
            "-t", "120", "-pix_fmt", "yuv420p", "-g", "20", "-c:v", "libx264",
            "-c:a", "aac", "-f", "mpegts", str(source),
        ], check=True)
        return io.BytesIO(source.read_bytes())

    def run_session(self, stream, chat, **options):
        settings = Settings(library_root=str(self.folder / "library"), **options)
        saved, statuses = [], []
        session = LiveSession(
            FFMPEG, FFPROBE, "sky", settings, Preset(), self.folder / "db.sqlite",
            threading.Event(), statuses.append, saved.append,
        )
        return session.run(stream, chat), saved, statuses

    def test_chat_laughter_creates_one_clip(self):
        # Реакция на 75-й секунде; чат пишет с задержкой 5 секунд.
        laughing = [ChatMessage(80 + i * 0.2, f"user{i}", "АХАХАХАХ") for i in range(15)]
        chat = FakeChat(laughing)
        report, saved, statuses = self.run_session(self.stream("0"), chat)
        self.assertEqual(report.saved, 1, report.message)
        clip = saved[0].clip
        self.assertTrue(clip.start < 75 < clip.end, clip)
        result = probe(FFPROBE, saved[0].path)
        self.assertEqual((result.width, result.height), (1080, 1920))
        self.assertAlmostEqual(result.duration, clip.end - clip.start, delta=0.6)
        self.assertTrue(chat.stopped)
        database = Database(self.folder / "db.sqlite")
        (saved_row,) = database.report_rows()
        database.close()
        messages = json.loads(saved_row["chat"])
        self.assertEqual(messages[0][1], "АХАХАХАХ")
        self.assertEqual(len(messages[0]), 2)  # только время и текст, без ника
        self.assertIn("motion", json.loads(saved_row["metrics"]))
        database = Database(self.folder / "db.sqlite")
        row = database.existing_clips()[0]
        database.close()
        self.assertTrue(row["source_owned"])
        fragment = probe(FFPROBE, Path(row["source_path"]))
        self.assertGreaterEqual(fragment.duration + 0.6, row["source_start"] + row["source_duration"])
        self.assertEqual((statuses[-1].clips, statuses[-1].events), (1, 1))
        database = Database(self.folder / "db.sqlite")
        self.assertEqual(database.clip_count(), 1)
        database.close()
        self.assertEqual(list((self.folder / "library" / BUFFER_DIR).iterdir()), [])

    def test_threshold_applies_to_final_chat_score(self):
        """В режиме «Смех в чате» клип с итоговой оценкой ниже порога не вырезается."""
        from unittest import mock

        laughing = [ChatMessage(80 + i * 0.2, f"user{i}", "АХАХАХАХ") for i in range(15)]
        for final, expected in ((30, 0), (70, 1)):
            with self.subTest(final=final), mock.patch("streamix.live.chat_score",
                                                       lambda score, features: final):
                chat = FakeChat(laughing)
                chat.total = len(laughing)
                folder = self.folder / f"run{final}"
                folder.mkdir()
                settings = Settings(library_root=str(folder), scoring_mode="chat",
                                    interest_threshold=50)
                saved = []
                report = LiveSession(
                    FFMPEG, FFPROBE, "sky", settings, Preset(), folder / "db.sqlite",
                    threading.Event(), lambda s: None, saved.append,
                ).run(self.stream("0"), chat)
                self.assertEqual(report.saved, expected, report.message)
                if expected:
                    database = Database(folder / "db.sqlite")
                    (row,) = database.report_rows()
                    database.close()
                    self.assertEqual(row["score"], final)
                    self.assertEqual(json.loads(row["metrics"])["classic_score"], 100)

    def test_deleted_recording_is_not_used(self):
        folder = self.folder / "buffer"
        folder.mkdir()
        segments = [Segment(folder / f"{i}.ts", i * 10.0, i * 10.0 + 10) for i in range(30)]
        for segment in segments[12:]:  # первые две минуты уже удалены очисткой
            segment.path.write_bytes(b"x")
        session = LiveSession(
            FFMPEG, FFPROBE, "sky", Settings(library_root=str(self.folder)), Preset(),
            self.folder / "db.sqlite", threading.Event(), None, None,
        )
        session.history.loudness = np.zeros(600)
        session.history.events = lambda _: [Event(50, 55, 52, 90, ("laugh",)), Event(125, 130, 127, 90, ("laugh",))]
        saved = []
        session._save = lambda event, available, *_: saved.append((event.peak, available[0].start))
        session._make_clips(segments, 300.0, FakeChat(), None, True)
        self.assertEqual(saved, [(127, 120.0)])

    def test_banner_in_live_clip(self):
        advert = self.folder / "ad.mp4"
        subprocess.run([FFMPEG, "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=30",
                        "-t", "3", "-pix_fmt", "yuv420p", str(advert)], check=True)
        chat = FakeChat([ChatMessage(80 + i * 0.2, f"user{i}", "АХАХАХАХ") for i in range(15)])
        report, saved, _ = self.run_session(
            self.stream("0"), chat, banner_enabled=True, banner_path=str(advert)
        )
        self.assertEqual(report.saved, 1, report.message)
        clip = saved[0].clip
        self.assertAlmostEqual(
            probe(FFPROBE, saved[0].path).duration, clip.end - clip.start + 3, delta=0.6
        )

    def test_manual_cut_saves_marked_moment_as_liked(self):
        settings = Settings(library_root=str(self.folder / "library"))
        saved = []
        session = LiveSession(
            FFMPEG, FFPROBE, "sky", settings, Preset(), self.folder / "db.sqlite",
            threading.Event(), lambda _: None, saved.append,
        )
        chat = FakeChat()
        # Нажатие на 70-й секунде записи; в тихом потоке сам алгоритм ничего бы не вырезал.
        session._marked.append(70.0)
        report = session.run(self.stream("0"), chat)
        self.assertEqual(report.saved, 1, report.message)
        clip = saved[0].clip
        self.assertAlmostEqual(clip.end, 72.0, delta=0.1)
        self.assertAlmostEqual(clip.end - clip.start, 30.0, delta=0.1)
        self.assertIn("manual", clip.event.reasons)
        database = Database(self.folder / "db.sqlite")
        row = database.existing_clips()[0]
        self.assertEqual(database.feedback(saved[0].clip_id), (True, ()))
        database.close()
        # Исходник с запасом по краям, чтобы клип можно было удлинить.
        fragment = probe(FFPROBE, Path(row["source_path"]))
        self.assertGreater(row["source_start"], 5)
        self.assertGreater(fragment.duration - row["source_start"] - row["source_duration"], 3)

    def test_calm_stream_gives_no_clips(self):
        report, saved, _ = self.run_session(self.stream("0"), FakeChat())
        self.assertEqual((report.saved, saved), (0, []))
