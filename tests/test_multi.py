"""Несколько эфиров одновременно. Сеть не используется: потоки и чат поддельные."""

import importlib.util
import io
import os
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from streamix.analysis.chat import ChatMessage
from streamix.clips.presets import Preset
from streamix.core.database import Database
from streamix.core.environment import find_tool
from streamix.core.settings import Settings, SettingsManager
from streamix.core.twitch_url import MAX_STREAMS, parse_channels

HAS_QT = importlib.util.find_spec("PySide6") is not None
FFMPEG = find_tool("ffmpeg")
FFPROBE = find_tool("ffprobe")


class ParseChannelsTest(unittest.TestCase):
    def test_empty_fields_are_skipped(self):
        self.assertEqual(
            parse_channels(["twitch.tv/Sky", "  ", "https://www.twitch.tv/moon"]),
            ([(0, "sky"), (2, "moon")], ""),
        )
        self.assertTrue(parse_channels([""])[1])

    def test_mistakes_stop_everything(self):
        channels, problem = parse_channels(["twitch.tv/sky", "youtube.com/x"])
        self.assertEqual(channels, [])
        self.assertIn("Поле 2", problem)
        self.assertIn("уже добавлен", parse_channels(["twitch.tv/sky", "twitch.tv/SKY"])[1])
        many = [f"twitch.tv/name{i}" for i in range(MAX_STREAMS + 1)]
        self.assertIn(str(MAX_STREAMS), parse_channels(many)[1])
        self.assertEqual(len(parse_channels(many[:MAX_STREAMS])[0]), MAX_STREAMS)


@unittest.skipUnless(FFMPEG and FFPROBE, "нужны FFmpeg и FFprobe")
class ParallelSessionsTest(unittest.TestCase):
    def test_sessions_share_database_and_render_queue(self):
        from streamix import live

        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        source = root / "live.ts"
        subprocess.run([
            FFMPEG, "-v", "error", "-f", "lavfi", "-i", "color=size=320x180:rate=10",
            "-f", "lavfi", "-i", "sine=frequency=300", "-t", "120", "-pix_fmt", "yuv420p",
            "-g", "20", "-c:v", "libx264", "-c:a", "aac", "-f", "mpegts", str(source),
        ], check=True)
        Database(root / "db.sqlite").close()
        slots = threading.BoundedSemaphore(1)
        running, peak, lock = [0], [0], threading.Lock()
        original = live.export_clip

        def counted(*args, **kwargs):
            with lock:
                running[0] += 1
                peak[0] = max(peak[0], running[0])
            try:
                time.sleep(0.5)
                return original(*args, **kwargs)
            finally:
                with lock:
                    running[0] -= 1

        class Chat:
            connected, total, origin = True, 0, 0.0
            start = stop = lambda self: None

            def messages(self, since=0.0):
                laughing = [ChatMessage(80 + i * 0.2, f"u{i}", "АХАХАХАХ") for i in range(15)]
                return [m for m in laughing if m.time >= since]

        reports = {}

        def run(channel):
            session = live.LiveSession(
                FFMPEG, FFPROBE, channel, Settings(library_root=str(root / "library")), Preset(),
                root / "db.sqlite", threading.Event(), lambda _: None, lambda _: None, slots,
            )
            reports[channel] = session.run(io.BytesIO(source.read_bytes()), Chat())

        with mock.patch.object(live, "export_clip", counted):
            threads = [threading.Thread(target=run, args=(name,)) for name in ("one", "two", "three")]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=180)
        self.assertEqual(
            {name: report.saved for name, report in reports.items()},
            {"one": 1, "two": 1, "three": 1},
        )
        self.assertEqual(peak[0], 1)
        database = Database(root / "db.sqlite")
        rows = database.existing_clips()
        database.close()
        self.assertEqual({row["streamer"] for row in rows}, {"one", "two", "three"})
        for row in rows:
            self.assertEqual(Path(row["file_path"]).parent.parent.name, row["streamer"])


@unittest.skipUnless(HAS_QT, "PySide6 не установлен")
class LivePanelTest(unittest.TestCase):
    def setUp(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        self.app = QApplication.instance() or QApplication([])
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def wait(self, condition):
        started = time.time()
        while not condition():
            self.assertLess(time.time() - started, 15)
            self.app.processEvents()
            time.sleep(0.02)

    def test_fields_are_added_and_removed(self):
        from streamix.ui.streams import StreamList

        streams = StreamList()
        self.assertTrue(streams.rows[0].remove_button.isHidden())
        for _ in range(20):
            streams.add_button.click()
        self.assertEqual(len(streams.rows), MAX_STREAMS)
        self.assertFalse(streams.add_button.isEnabled())
        streams.set_urls(["a", "b"])
        self.assertEqual(streams.urls(), ["a", "b"])
        streams.rows[0].remove_button.click()
        self.assertEqual(streams.urls(), ["b"])

    def test_streams_run_stop_and_fail_independently(self):
        from streamix.live import LiveReport
        from streamix.ui import live_panel
        from streamix.ui.main_window import MainWindow

        manual = []

        class Stream:
            def close(self):
                pass

        def open_stream(channel):
            if channel == "offline":
                raise RuntimeError("Трансляция неактивна.")
            return Stream()

        class Session:
            def __init__(self, ffmpeg, ffprobe, channel, settings, preset, database_path,
                         cancel, on_status, on_clip, slots, look):
                self.channel, self.cancel, self.slots = channel, cancel, slots

            def request_manual(self):
                manual.append(self.channel)

            def run(self, stream, chat):
                self.cancel.wait(30)
                return LiveReport(saved=2, stopped_by_user=True)

        settings = SettingsManager(self.root / "settings.json")
        settings.update(library_root=str(self.root / "clips"))
        database = Database(self.root / "library.db")
        self.addCleanup(database.close)
        patches = (
            mock.patch.object(live_panel, "open_stream", open_stream),
            mock.patch.object(live_panel, "LiveSession", Session),
            mock.patch.object(live_panel, "ChatReader", lambda channel: None),
            mock.patch.object(live_panel, "find_tool", lambda *a: "tool"),
            mock.patch.object(live_panel.hotkey.GlobalHotkey, "register", lambda *a: False),
            mock.patch.object(live_panel.QApplication, "beep", lambda: None),
        )
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        window = MainWindow(settings, database)
        self.addCleanup(window.close)
        panel = window.analysis.live

        window.dashboard.streams.set_urls(
            ["twitch.tv/first", "twitch.tv/offline", "twitch.tv/second"]
        )
        window.dashboard.start_button.click()
        self.assertEqual(panel.streams.urls(), window.dashboard.streams.urls())
        first, offline, second = panel.streams.rows
        self.wait(lambda: "неактивна" in offline.status.text())
        self.wait(lambda: all(r.session for r in panel.runs if r.channel != "offline"))
        self.assertTrue(window.analysis.busy)
        self.assertFalse(window.dashboard.start_button.isEnabled())
        self.assertFalse(panel.streams.add_button.isEnabled())
        self.assertEqual(
            [panel.cut_target.itemText(i) for i in range(panel.cut_target.count())],
            ["first", "second"],
        )
        panel.cut_target.setCurrentText("second")
        panel.cut_button.click()
        self.assertEqual(manual, ["second"])

        first.stop_button.click()
        self.wait(lambda: "остановлено" in first.status.text())
        self.assertTrue(panel.active)
        self.assertFalse(second.stop_button.isHidden())

        stop = window.dashboard.stop_button
        self.assertEqual((stop.text(), stop.isEnabled()), ("Остановить анализ", True))
        stop.click()
        self.assertFalse(stop.isEnabled())
        self.wait(lambda: not panel.active)
        self.assertEqual(window.analysis.status.text(), "Остановлено. Сохранено клипов: 4.")
        self.assertFalse(window.analysis.busy)
        self.assertTrue(panel.start_button.isEnabled())
        self.assertTrue(window.dashboard.start_button.isEnabled())
        self.assertEqual((stop.text(), stop.isEnabled()), ("Остановить анализ", False))

    def _waiting_window(self, open_stream, session):
        from streamix.ui import live_panel
        from streamix.ui.main_window import MainWindow

        settings = SettingsManager(self.root / "settings.json")
        settings.update(library_root=str(self.root / "clips"))
        database = Database(self.root / "library.db")
        self.addCleanup(database.close)
        patches = (
            mock.patch.object(live_panel, "open_stream", open_stream),
            mock.patch.object(live_panel, "LiveSession", session),
            mock.patch.object(live_panel, "ChatReader", lambda channel: None),
            mock.patch.object(live_panel, "find_tool", lambda *a: "tool"),
            mock.patch.object(live_panel, "WAIT_SECONDS", 0.05),
            mock.patch.object(live_panel.hotkey.GlobalHotkey, "register", lambda *a: False),
        )
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        window = MainWindow(settings, database)
        self.addCleanup(window.close)
        self.addCleanup(window.analysis.live.wait)
        self.addCleanup(window.analysis.live.stop_all)
        return window, settings

    def test_waits_for_stream_and_for_the_next_one(self):
        from streamix.live import LiveReport
        from streamix.sources.twitch import TwitchUnavailable

        online = threading.Event()
        sessions = []

        class Stream:
            def close(self):
                pass

        def open_stream(channel):
            if not online.is_set():
                raise TwitchUnavailable("Трансляция неактивна.")
            return Stream()

        class Session:
            def __init__(self, *args):
                sessions.append(self)

            def run(self, stream, chat):
                online.clear()  # эфир кончился
                return LiveReport(saved=2)

        window, settings = self._waiting_window(open_stream, Session)
        window.dashboard.streams.wait_box.setChecked(True)
        panel = window.analysis.live
        self.assertTrue(panel.streams.wait_box.isChecked())
        self.assertTrue(settings.current.wait_stream)
        window.dashboard.streams.set_urls(["twitch.tv/later"])
        window.dashboard.start_button.click()
        self.assertFalse(panel.streams.wait_box.isEnabled())
        run = panel.runs[0]
        self.wait(lambda: run.waiting)
        self.assertEqual(run.state().state, "waiting")
        self.assertEqual(sessions, [])
        panel.cut_button.click()
        self.assertIn("ещё не начался", panel.cut_info.text())

        online.set()
        self.wait(lambda: run.saved == 0 and len(sessions) == 1 and run.waiting)
        online.set()
        self.wait(lambda: len(sessions) == 2 and run.waiting)
        self.assertTrue(panel.active)

        panel.runs[0].row.stop_button.click()
        self.wait(lambda: not panel.active)
        self.assertIn("остановлено. Сохранено клипов: 4", run.row.status.text())
        self.assertTrue(panel.streams.wait_box.isEnabled())

    def test_without_waiting_offline_channel_fails_at_once(self):
        from streamix.sources.twitch import TwitchUnavailable

        def open_stream(channel):
            raise TwitchUnavailable("Трансляция неактивна.")

        window, settings = self._waiting_window(open_stream, None)
        self.assertFalse(settings.current.wait_stream)
        window.dashboard.streams.set_urls(["twitch.tv/offline"])
        window.dashboard.start_button.click()
        panel = window.analysis.live
        self.wait(lambda: not panel.active)
        self.assertEqual(panel.runs[0].state().state, "failed")

    def test_dropped_stream_is_reconnected_a_few_times(self):
        from streamix.live import LiveReport
        from streamix.sources.twitch import TwitchUnavailable
        from streamix.ui import live_panel

        opened, sessions = [], []

        class Stream:
            def close(self):
                pass

        def open_stream(channel):
            opened.append(channel)
            if len(opened) in (1, 3):  # эфир, потом сбой, потом снова эфир
                return Stream()
            raise TwitchUnavailable("Трансляция неактивна.")

        class Session:
            def __init__(self, *args):
                sessions.append(self)

            def run(self, stream, chat):
                return LiveReport(saved=1, message="Поток прервался.")

        window, settings = self._waiting_window(open_stream, Session)
        with mock.patch.object(live_panel, "RECONNECT_SECONDS", 0.05):
            window.dashboard.streams.set_urls(["twitch.tv/drop"])
            window.dashboard.start_button.click()
            panel = window.analysis.live
            self.wait(lambda: not panel.active)
        self.assertEqual(len(sessions), 2)
        # Коротко работавший эфир не начинает счёт попыток заново.
        self.assertEqual(len(opened), 1 + live_panel.RECONNECTS)
        self.assertIn("Сохранено клипов: 2. Поток прервался.", panel.runs[0].row.status.text())

    def test_closing_during_analysis_asks_first(self):
        from PySide6.QtWidgets import QMessageBox
        from streamix.live import LiveReport

        class Stream:
            def close(self):
                pass

        class Session:
            def __init__(self, *args):
                self.cancel = args[7]

            def run(self, stream, chat):
                self.cancel.wait(30)
                return LiveReport(stopped_by_user=True)

        window, settings = self._waiting_window(lambda channel: Stream(), Session)
        window.show()
        with mock.patch("streamix.core.power.keep_awake") as awake:
            window.dashboard.streams.set_urls(["twitch.tv/online"])
            window.dashboard.start_button.click()
            self.assertEqual(awake.call_args.args, (True,))
            with mock.patch.object(QMessageBox, "question",
                                   lambda *a, **k: QMessageBox.StandardButton.No):
                self.assertFalse(window.close())
            panel = window.analysis.live
            self.assertTrue(panel.active)
            panel.stop_all()
            self.wait(lambda: not panel.active)
            self.assertEqual(awake.call_args.args, (False,))
        window.hide()

    def test_second_copy_is_refused(self):
        from streamix.core.instance import single_instance

        free, first = single_instance(self.root)
        self.assertTrue(free)
        self.assertFalse(single_instance(self.root)[0])
        first.unlock()
        self.assertTrue(single_instance(self.root)[0])

    def test_load_is_explained_for_many_streams(self):
        from streamix.ui.live_panel import load_note

        self.assertEqual(load_note(3, None), "")
        text = load_note(10, 100 * 1024 ** 3)
        self.assertIn("80 Мбит/с", text)
        self.assertIn("13 ГБ", text)


if __name__ == "__main__":
    unittest.main()
