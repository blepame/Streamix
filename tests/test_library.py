import importlib.util
import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

from streamix import library
from streamix.core.database import Database, NewClip
from streamix.core.environment import find_tool
from streamix.core.settings import SettingsManager
from streamix.live import remove_stale_buffers

FFMPEG = find_tool("ffmpeg")
HAS_QT = importlib.util.find_spec("PySide6") is not None


class LibraryTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.database = Database(self.folder / "db.sqlite")
        self.addCleanup(self.database.close)

    def add(self, name, streamer="Sky", day="2026-12-01", score=80):
        path = self.folder / f"{name}.mp4"
        path.write_bytes(b"12345")
        return self.database.add_clip(NewClip(
            streamer=streamer, title=name, file_path=str(path), stream_date=day,
            duration=20, size_bytes=5, score=score, event_start=1, event_end=2,
        )), path

    def test_folders_filters_sort_and_statistics(self):
        first, _ = self.add("a", score=30)
        self.add("b", day="2026-12-02", score=90)
        self.add("c", streamer="Other", score=50)
        self.database.set_feedback(first, False)
        clips = self.database.existing_clips()
        self.assertEqual(library.folders(clips), {
            "Other": {"2026-12-01": 1}, "Sky": {"2026-12-02": 1, "2026-12-01": 1},
        })
        titles = lambda **options: [c["title"] for c in library.select(clips, **options)]
        self.assertEqual(titles(sort="best"), ["b", "c", "a"])
        self.assertEqual(titles(streamer="Sky", day="2026-12-01"), ["a"])
        self.assertEqual(titles(category="high"), ["b"])
        self.assertEqual(titles(text="OTH"), ["c"])
        numbers = library.statistics(library.select(clips, streamer="Sky"))
        self.assertEqual(
            (numbers.count, numbers.days, numbers.high, numbers.disliked, numbers.size_bytes),
            (2, 2, 1, 1, 10),
        )

    def test_reused_name_keeps_the_old_answer(self):
        first, path = self.add("Sky_001")
        self.database.set_feedback(first, False, ("talk",))
        path.unlink()
        second, _ = self.add("Sky_001")  # то же имя снова свободно
        self.assertNotEqual(first, second)
        self.assertEqual([a.reasons for a in self.database.answers()], [("talk",)])
        self.assertEqual(self.database.feedback(second), (None, ()))
        self.assertEqual([c["id"] for c in self.database.existing_clips()], [second])

        # То же при переименовании в освободившееся имя и ещё одном повторе.
        third, other = self.add("other")
        self.database.set_feedback(second, True)
        path.unlink()
        library.rename(self.database, third, other, "Sky_001")
        self.assertEqual(len(self.database.answers()), 2)

    def test_renamed_and_moved_files_are_found_again(self):
        root = self.folder / "lib"
        day = root / "Lists" / "Sky" / "2026-12-02"
        day.mkdir(parents=True)

        def clip(name, size):
            path = day / f"{name}.mp4"
            path.write_bytes(b"x" * size)
            clip_id = self.database.add_clip(NewClip(
                streamer="Sky", title=name, file_path=str(path), stream_date="2026-12-02",
                duration=20, size_bytes=size, score=80, event_start=1, event_end=2,
            ))
            return clip_id, path

        renamed, a = clip("a", 11)
        moved, b = clip("b", 22)
        _, twin1 = clip("t1", 33)
        _, twin2 = clip("t2", 33)
        _, gone = clip("gone", 44)
        self.database.set_feedback(renamed, True)
        a.rename(day / "Хороший.mp4")
        b.rename(root / "Lists" / "Лучшее.mp4")
        twin1.rename(day / "u1.mp4")  # два одинаковых по размеру: гадать нельзя
        twin2.rename(day / "u2.mp4")
        gone.unlink()
        (self.folder / "outside.mp4").write_bytes(b"x" * 44)  # вне Lists не ищем
        self.assertEqual(library.relink_moved(self.database, str(root)), 2)
        titles = sorted(c["title"] for c in self.database.existing_clips())
        self.assertEqual(titles, ["Лучшее", "Хороший"])
        self.assertEqual(self.database.feedback(renamed), (True, ()))
        self.assertEqual(library.relink_moved(self.database, str(root)), 0)
        self.assertEqual(library.relink_moved(self.database, ""), 0)

    def test_rename(self):
        clip_id, path = self.add("a")
        _, other = self.add("b")
        for bad in ("", "..", "x/y", "b"):
            with self.assertRaises(ValueError, msg=bad):
                library.rename(self.database, clip_id, path, bad)
        self.assertTrue(path.exists() and other.exists())
        target = library.rename(self.database, clip_id, path, "Новое имя")
        self.assertTrue(target.exists())
        self.assertIn("Новое имя", [c["title"] for c in self.database.existing_clips()])

    def test_only_old_buffers_are_removed(self):
        for name in ("old", "fresh"):
            (self.folder / "buffers" / name).mkdir(parents=True)
        past = time.time() - 7200
        os.utime(self.folder / "buffers" / "old", (past, past))
        remove_stale_buffers(self.folder / "buffers")
        self.assertEqual([p.name for p in (self.folder / "buffers").iterdir()], ["fresh"])

    def test_calibration_header_is_one_phrase(self):
        from streamix.detection.calibration import brief

        self.assertEqual(
            brief("Ответов: 40. Пока по ним не получается угадывать лучше случайного, "
                  "оценка не меняется."),
            "Ответов: 40, на оценку пока не влияют.",
        )
        self.assertEqual(brief("Оценка подстраивается по 40 ответам (на проверке угадано 70%)."),
                         "Оценка подстраивается по 40 ответам (на проверке угадано 70%).")
        self.assertEqual(brief("nick, своя настройка. Оценка подстраивается."),
                         "nick, своя настройка.")

    @unittest.skipUnless(HAS_QT and FFMPEG, "нужны PySide6 и FFmpeg")
    def test_viewer_plays_to_the_end(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtCore import QThreadPool
        from PySide6.QtWidgets import QApplication

        from streamix.media.probe import MediaError
        from streamix.ui.viewer import ClipViewer

        app = QApplication.instance() or QApplication([])
        path = self.folder / "clip.mp4"
        subprocess.run([FFMPEG, "-v", "error", "-f", "lavfi", "-i",
                        "testsrc2=size=1080x1920:rate=30", "-f", "lavfi", "-i", "sine", "-t", "2",
                        "-pix_fmt", "yuv420p", str(path)], check=True)
        settings = SettingsManager(self.folder / "settings.json")
        settings.update(preview_volume=0)
        still = self.folder / "still.png"
        subprocess.run([FFMPEG, "-v", "error", "-i", str(path), "-frames:v", "1", str(still)],
                       check=True)
        viewer = ClipViewer(settings, path, still=str(still))
        # Окно готово сразу: картинка на месте, видео ещё читается, пробел ничего не ломает.
        self.assertIsNone(viewer.info)
        self.assertIsNotNone(viewer.screen_view.image)
        self.assertFalse(viewer.button.isEnabled())
        viewer.toggle()
        started = time.time()
        while viewer.info is None or viewer.player.cancel is not None:
            self.assertLess(time.time() - started, 30)
            app.processEvents()
            time.sleep(0.01)
        self.assertEqual(viewer.position.value(), 20)
        self.assertIsNotNone(viewer.screen_view.image)
        viewer.done(0)

        closed = ClipViewer(settings, path)  # закрыли раньше, чем прочитался файл
        closed.done(0)
        self.assertTrue(QThreadPool.globalInstance().waitForDone(30000))
        app.processEvents()
        self.assertIsNone(closed.player.cancel)
        with self.assertRaises(MediaError):
            ClipViewer(settings, self.folder / "missing.mp4")

    @unittest.skipUnless(HAS_QT and FFMPEG, "нужны PySide6 и FFmpeg")
    def test_viewer_without_preset_plays_only_the_clip_range(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        from streamix.ui.viewer import ClipViewer

        app = QApplication.instance() or QApplication([])
        source = self.folder / "source.mp4"
        subprocess.run([FFMPEG, "-v", "error", "-f", "lavfi", "-i",
                        "testsrc2=size=640x360:rate=30", "-f", "lavfi", "-i", "sine", "-t", "6",
                        "-pix_fmt", "yuv420p", str(source)], check=True)
        settings = SettingsManager(self.folder / "settings.json")
        self.assertFalse(settings.current.show_without_preset)
        settings.update(preview_volume=0, show_without_preset=True)
        self.assertTrue(SettingsManager(self.folder / "settings.json").current.show_without_preset)
        viewer = ClipViewer(settings, source, title="клип (без пресета)", plain=True)
        self.assertEqual(viewer.windowTitle(), "клип (без пресета)")
        # окно сразу 16:9, без картинки-заглушки 9:16, которая потом меняла бы размер
        self.assertEqual((viewer.screen_view.sizeHint().width(), viewer.screen_view.sizeHint().height()), (960, 540))
        self.assertIsNone(viewer.screen_view.image)
        started = time.time()
        while viewer.info is None or viewer.player.cancel is not None:
            self.assertLess(time.time() - started, 30)
            app.processEvents()
            time.sleep(0.01)
        self.assertEqual(viewer.total, 6.0)  # весь исходник, а не отрезок клипа
        self.assertEqual(viewer.position.maximum(), 60)
        self.assertEqual(viewer.position.value(), 60)
        viewer.show()
        app.processEvents()
        before = viewer.screen_view.width()
        viewer.resize(1500, 1000)  # экран растёт вместе с окном
        app.processEvents()
        self.assertGreater(viewer.screen_view.width(), max(before, 1300))
        self.assertEqual(viewer.screen_view.aspect, 16 / 9)
        viewer.done(0)

    @unittest.skipUnless(FFMPEG, "нужен FFmpeg")
    def test_plain_export_keeps_the_source_frame(self):
        from streamix.clips.exporter import export_clip
        from streamix.clips.presets import Preset
        from streamix.media.probe import probe

        ffprobe = find_tool("ffprobe")
        source = self.folder / "source.mp4"
        subprocess.run([FFMPEG, "-v", "error", "-f", "lavfi", "-i",
                        "testsrc2=size=640x360:rate=30", "-f", "lavfi", "-i", "sine", "-t", "5",
                        "-pix_fmt", "yuv420p", str(source)], check=True)
        output = self.folder / "plain.mp4"
        export_clip(FFMPEG, ffprobe, probe(ffprobe, source), 1.0, 2.0, output,
                    Preset(mode="game_cam", title="не должно быть видно"), "software", plain=True)
        result = probe(ffprobe, output)
        self.assertEqual((result.width, result.height), (640, 360))
        self.assertAlmostEqual(result.duration, 2.0, delta=0.3)
        self.assertTrue(result.has_audio)
