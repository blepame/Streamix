"""Дорожки редактора: модель, микс в предпросмотре, готовый файл и окно."""

import os
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
from PySide6.QtCore import QEvent, QPoint, Qt
from PySide6.QtGui import QColor, QImage, QKeyEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from streamix.clips import layers as tracks
from streamix.clips import overlays
from streamix.clips.banner import Banner
from streamix.clips.exporter import export_clip
from streamix.clips.layers import Layer
from streamix.clips.presets import Preset, PresetManager
from streamix.clips.title import text_plate
from streamix.core.database import Database, NewClip
from streamix.core.environment import find_tool
from streamix.core.settings import SettingsManager
from streamix.media.probe import MediaError, probe
from streamix.ui import mixer
from streamix.ui.frame_cache import FrameCache
from streamix.ui.studio import StudioEditor

FFMPEG, FFPROBE = find_tool("ffmpeg", ""), find_tool("ffprobe", "")


class ModelTests(unittest.TestCase):
    def test_tracks_appear_and_disappear(self):
        layers, first = tracks.add((), Layer("image", 0, 3, path="a.png"))
        layers, second = tracks.add(layers, Layer("image", 1, 3, path="b.png"))  # место занято
        layers, third = tracks.add(layers, Layer("text", 5, 2, text="x"))
        self.assertEqual([layer.track for layer in layers], [0, 1, 0])
        layers = tracks.change(layers, second, start=8.0, track=0)
        self.assertEqual(tracks.tracks(layers, "picture"), 1)
        layers = tracks.change(layers, third, track=7)
        self.assertEqual(layers[third].track, 1)  # пустые дорожки не копятся
        self.assertEqual(len(tracks.remove(layers, first)), 2)
        # звуки нумеруются отдельно и картинкам не мешают
        layers, sound = tracks.add(layers, Layer("sound", 0, 3, path="m.mp3"))
        self.assertEqual((layers[sound].track, tracks.tracks(layers, "sound")), (0, 1))

    def test_muted_track_is_neither_seen_nor_heard(self):
        layers = (Layer("sound", 0.0, 2.0, path="t", full=2.0), Layer("image", 0.0, 2.0, path="a"))
        layers = tracks.toggle_mute(layers, "sound", 0)
        self.assertEqual([layer.muted for layer in layers], [True, False])
        tone = np.full((mixer.RATE * 2, 2), 1000, dtype=np.int16)
        chunk = bytes(1600 * 4)
        self.assertIs(mixer.mix(chunk, 0.5, layers, {"t": tone}), chunk)
        self.assertEqual(tracks.visible(tracks.toggle_mute(layers, "picture", 0), 1.0), [])
        layers, added = tracks.add(layers, Layer("sound", 3.0, 1.0, path="t"))
        self.assertTrue(layers[added].muted)  # новый слой на выключенной дорожке тоже молчит

    def test_trim_and_split_of_sound_skip_the_file(self):
        layers = (Layer("sound", 4.0, 6.0, path="m.mp3", full=20.0, fade_out=1.0),)
        cut = tracks.trim(layers, 0, True, 6.0)[0]
        self.assertEqual((cut.start, cut.length, cut.offset), (6.0, 4.0, 2.0))
        self.assertEqual(tracks.trim(layers, 0, True, 0.0)[0].start, 4.0)  # раньше файла нечего
        self.assertEqual(tracks.trim(layers, 0, False, 99.0)[0].length, 20.0)  # не длиннее файла
        first, second = tracks.split(layers, 0, 7.0)
        self.assertEqual((first.length, second.start, second.offset), (3.0, 7.0, 3.0))
        self.assertEqual((first.fade_out, second.fade_out), (0.0, 1.0))

    def test_project_round_trip(self):
        layers = (Layer("text", 1.0, 2.0, text="привет", size=1.5),)
        self.assertEqual(tracks.from_dicts(tracks.to_dicts(layers)), layers)
        self.assertEqual(tracks.from_dicts([{"kind": "video", "start": 0, "length": 1}]), ())

    def test_preview_mix(self):
        tone = np.full((mixer.RATE * 2, 2), 1000, dtype=np.int16)
        layers = (Layer("sound", 1.0, 1.0, path="t", volume=0.5, full=2.0),)
        chunk = bytes(1600 * 4)
        self.assertIs(mixer.mix(chunk, 0.0, layers, {"t": tone}), chunk)
        inside = np.frombuffer(mixer.mix(chunk, 1.5, layers, {"t": tone}), np.int16)
        self.assertEqual(set(inside.tolist()), {500})
        edge = np.frombuffer(mixer.mix(chunk, 1.0 - 800 / mixer.RATE, layers, {"t": tone}),
                             np.int16)
        self.assertEqual((edge[0], edge[-1]), (0, 500))  # слой начинается внутри порции


def make(folder: Path, name: str, *args) -> Path:
    path = folder / name
    subprocess.run([FFMPEG, "-y", "-v", "error", *args, str(path)], check=True)
    return path


def loudness(path: Path, start: float, length: float = 0.4) -> float:
    data = subprocess.run(
        [FFMPEG, "-v", "error", "-ss", str(start), "-t", str(length), "-i", str(path),
         "-map", "0:a:0", "-ac", "1", "-f", "s16le", "-"], capture_output=True, check=True).stdout
    return float(np.abs(np.frombuffer(data, np.int16).astype(np.float32)).mean())


def pixel(path: Path, moment: float, x: int, y: int) -> tuple[int, int, int]:
    data = subprocess.run(
        [FFMPEG, "-v", "error", "-ss", str(moment), "-i", str(path), "-frames:v", "1",
         "-pix_fmt", "rgb24", "-f", "rawvideo", "-"], capture_output=True, check=True).stdout
    at = (y * 1080 + x) * 3
    return tuple(data[at:at + 3])


@unittest.skipUnless(FFMPEG and FFPROBE, "нет FFmpeg")
class MediaTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.folder = Path(tempfile.mkdtemp())
        video = ["-f", "lavfi", "-i", "color=c=black:s=640x360:r=30:d=12"]
        cls.quiet = make(cls.folder, "quiet.mp4", *video, "-f", "lavfi", "-i",
                         "anullsrc=r=48000:cl=stereo", "-t", "12", "-c:v", "libx264",
                         "-g", "30", "-c:a", "aac")
        cls.mute = make(cls.folder, "mute.mp4", *video, "-c:v", "libx264", "-g", "30")
        cls.music = make(cls.folder, "music.wav", "-f", "lavfi", "-i", "sine=f=440:d=5")
        image = QImage(100, 100, QImage.Format.Format_RGB32)
        image.fill(QColor("#ff0000"))
        cls.red = cls.folder / "red.png"
        image.save(str(cls.red))

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.folder, ignore_errors=True)

    def layers(self):
        return (
            Layer("sound", 2.0, 2.0, path=str(self.music), full=5.0),
            Layer("image", 1.0, 2.0, path=str(self.red), x=0.5, y=0.25, size=0.5),
            Layer("text", 3.0, 2.0, text="Привет", y=0.75, size=1.0),
            Layer("sound", 30.0, 2.0, path=str(self.music), full=5.0),  # за концом клипа
        )

    def test_export_puts_layers_at_their_seconds(self):
        for source, pieces in ((self.quiet, None), (self.quiet, ((0.0, 3.0), (6.0, 9.0))),
                               (self.mute, None)):
            target = self.folder / f"out-{source.stem}-{bool(pieces)}.mp4"
            export_clip(FFMPEG, FFPROBE, probe(FFPROBE, source), 0.0, 6.0, target,
                        Preset(mode="crop"), "software", segments=pieces, layers=self.layers())
            self.assertLess(loudness(target, 0.8), 20)
            self.assertGreater(loudness(target, 2.5), 1000)
            self.assertLess(loudness(target, 4.6), 20)
            self.assertGreater(pixel(target, 1.5, 540, 480)[0], 200)
            self.assertLess(pixel(target, 4.0, 540, 480)[0], 40)
            plate, left, top = overlays.picture(self.layers()[2])  # поле плашки надписи слева
            self.assertGreater(sum(pixel(target, 4.0, left + 8, top + plate.height() // 2)), 600)
            self.assertEqual(list(self.folder.glob("*.part*")), [])

    def test_export_with_banner_and_music(self):
        banner = make(self.folder, "ad.mp4", "-f", "lavfi", "-i", "color=c=green:s=320x180:d=1",
                      "-c:v", "libx264")
        target = self.folder / "banner.mp4"
        export_clip(FFMPEG, FFPROBE, probe(FFPROBE, self.quiet), 0.0, 6.0, target,
                    Preset(mode="crop"), "software", layers=self.layers(),
                    banner=Banner(probe(FFPROBE, banner), moment=0.5))
        self.assertAlmostEqual(probe(FFPROBE, target).duration, 7.0, delta=0.2)
        self.assertGreater(loudness(target, 2.4), 1000)
        self.assertLess(loudness(target, 3.3), 20)      # на время баннера музыка замолкает
        self.assertGreater(loudness(target, 4.3), 1000)  # и продолжается после него

    def test_muted_tracks_are_left_out_of_the_file(self):
        loud = make(self.folder, "loud.mp4", "-f", "lavfi", "-i",
                    "color=c=black:s=640x360:r=30:d=6", "-f", "lavfi", "-i", "sine=f=200:d=6",
                    "-c:v", "libx264", "-c:a", "aac", "-shortest")
        info = probe(FFPROBE, loud)
        music = Layer("sound", 1.0, 2.0, path=str(self.music), full=5.0, muted=True)
        picture = Layer("image", 0.0, 5.0, path=str(self.red), y=0.25, muted=True)
        for pieces in (None, ((0.0, 2.0), (3.0, 6.0))):
            target = self.folder / f"muted-{bool(pieces)}.mp4"
            export_clip(FFMPEG, FFPROBE, info, 0.0, 5.0, target, Preset(mode="crop"),
                        "software", segments=pieces, layers=(music, picture), mute_main=True)
            self.assertLess(loudness(target, 1.5), 20)
            self.assertLess(pixel(target, 1.5, 540, 480)[0], 40)

    def test_missing_music_is_not_silently_dropped(self):
        with self.assertRaises(MediaError):
            export_clip(FFMPEG, FFPROBE, probe(FFPROBE, self.quiet), 0.0, 6.0,
                        self.folder / "none.mp4", Preset(mode="crop"), "software",
                        layers=(Layer("sound", 1.0, 2.0, path=str(self.folder / "no.mp3")),))

    def test_title_and_banner_are_edited_on_the_timeline(self):
        data = Path(tempfile.mkdtemp(dir=self.folder))
        clip_file = data / "clip.mp4"
        shutil.copy(self.quiet, clip_file)
        database = Database(data / "library.db")
        self.addCleanup(database.close)
        settings = SettingsManager(data / "settings.json")
        settings.update(banner_path=str(self.red), banner_moment=100, banner_still_seconds=2)
        clip_id = database.add_clip(NewClip(
            "s", "clip", str(clip_file), "2026-12-01", 8.0, 100, 50, 2.0, 4.0,
            source_path=str(self.quiet), source_start=1.0, source_duration=8.0))
        presets = PresetManager(data / "presets.json")
        editor = StudioEditor(settings, database, presets, clip_id)
        editor.resize(1500, 950)
        editor.present()
        self.wait(lambda: editor.preview.source is not None and not editor._cache_task)
        self.assertEqual(editor.timeline.special, {})
        editor.controls.title.setText("Заголовок клипа")  # набрали слева — появился на таймлайне
        editor.controls._edited()
        editor.banner_box.setChecked(True)
        self.wait(lambda: editor.preview.banner is not None)
        bar = editor.timeline
        self.assertEqual(sorted(bar.special), ["banner", "title"])
        self.assertAlmostEqual(bar.special["title"][1], 8.0, places=2)

        def drag(name, side, seconds):
            box = bar.special_box(name)
            x = {"right": box.right() - 2, "body": box.center().x(), "left": box.left() + 2}[side]
            start = QPoint(round(x), round(box.center().y()))
            finish = QPoint(round(x + seconds * bar._scale()), start.y())
            QTest.mousePress(bar, Qt.MouseButton.LeftButton, pos=start)
            QTest.mouseMove(bar, finish)
            QTest.mouseRelease(bar, Qt.MouseButton.LeftButton, pos=finish)

        drag("title", "right", -5.0)  # растянули на таймлайне — длительность слева та же
        self.assertAlmostEqual(editor.controls.preset.title_seconds, 3.0, delta=0.2)
        drag("title", "body", 2.0)
        self.assertAlmostEqual(editor.controls.preset.title_start, 2.0, delta=0.2)
        editor.preview.seek(1.0)
        self.assertEqual(editor.preview.screen.preset.title, "")  # ещё не его время
        editor.preview.seek(3.0)
        self.assertEqual(editor.preview.screen.preset.title, "Заголовок клипа")
        editor.undo()
        self.assertEqual(editor.controls.preset.title_start, 0.0)
        editor.redo()

        drag("banner", "body", -4.0)
        self.assertAlmostEqual(editor.extras.banner_moment, 0.4, delta=0.05)  # было 0,9: предел настройки
        drag("banner", "right", 1.0)
        self.assertAlmostEqual(editor.extras.banner_seconds, 3.0, delta=0.2)
        editor.save(replace_original=True)
        self.wait(lambda: not editor.rendering)
        self.assertAlmostEqual(database.get_clip(clip_id)["duration"], 11.0, delta=0.3)

        editor.select_special("title")
        self.assertEqual(editor.layer_panel.heading.text(), "Заголовок")
        editor.delete()
        self.assertEqual((editor.controls.preset.title, sorted(bar.special)), ("", ["banner"]))
        editor.undo()
        self.assertEqual(sorted(bar.special), ["banner", "title"])
        editor.close()
        self.wait(lambda: not editor.reading)

        again = StudioEditor(settings, database, presets, clip_id)
        self.assertAlmostEqual(again.extras.banner_moment, 0.4, delta=0.05)
        self.assertAlmostEqual(again.extras.title_start, 2.0, delta=0.2)
        again.close()
        self.wait(lambda: not again.reading)

    def test_title_shows_only_in_its_seconds(self):
        target = self.folder / "title.mp4"
        preset = Preset(mode="crop", title="Привет", title_y=0.5, title_start=2.0,
                        title_seconds=2.0)
        export_clip(FFMPEG, FFPROBE, probe(FFPROBE, self.quiet), 0.0, 6.0, target, preset,
                    "software")
        plate = text_plate("Привет", 1.0)
        spot = (540 - plate.width() // 2 + 8, 960)
        self.assertLess(sum(pixel(target, 1.0, *spot)), 100)
        self.assertGreater(sum(pixel(target, 3.0, *spot)), 600)
        self.assertLess(sum(pixel(target, 5.0, *spot)), 100)

    def test_frame_cache_serves_the_window_without_ffmpeg(self):
        info = probe(FFPROBE, self.quiet)  # 12 секунд
        cache = FrameCache(2.0, 20.0 if info.duration > 20 else info.duration, 640)
        cache.load(FFMPEG, info, threading.Event(), 4.0)
        self.assertIsNotNone(cache.frame(2.0))
        self.assertIsNotNone(cache.frame(11.0))
        video, audio = cache.piece(5.0, 1.0, True)
        self.assertEqual((len(list(video)), len(list(audio))), (30, 30))
        self.assertIsNone(cache.piece(0.0, 1.0, True))  # до окна: читать обычным путём
        video, _audio = cache.piece(11.0, 5.0, True)    # за концом файла — только то, что есть
        self.assertAlmostEqual(len(list(video)), 30, delta=2)

    def test_decode(self):
        samples = mixer.decode(FFMPEG, str(self.music), threading.Event())
        self.assertAlmostEqual(len(samples) / mixer.RATE, 5.0, delta=0.05)

    def wait(self, condition, seconds=60):
        end = time.monotonic() + seconds
        while not condition() and time.monotonic() < end:
            self.app.processEvents()
            time.sleep(0.02)
        self.assertTrue(condition())

    def test_window_adds_edits_saves_and_reopens_tracks(self):
        data = Path(tempfile.mkdtemp(dir=self.folder))
        clip_file = data / "clip.mp4"
        shutil.copy(self.quiet, clip_file)
        database = Database(data / "library.db")
        self.addCleanup(database.close)
        settings = SettingsManager(data / "settings.json")
        clip_id = database.add_clip(NewClip(
            "s", "clip", str(clip_file), "2026-12-01", 8.0, 100, 50, 2.0, 4.0,
            source_path=str(self.quiet), source_start=1.0, source_duration=8.0))
        presets = PresetManager(data / "presets.json")

        editor = StudioEditor(settings, database, presets, clip_id)
        editor.present()
        self.wait(lambda: editor.preview.source is not None and not editor._cache_task)
        self.assertIsNotNone(editor.preview.player.cache.piece(1.0, 8.0, True))
        editor.add_files([str(self.music), str(self.red)], 0.0, 0)
        self.wait(lambda: len(editor.layers) == 2 and not editor._sound_tasks)
        editor.timeline.set_playhead(1.0)
        editor.add_text()
        self.assertEqual(tracks.tracks(editor.layers, "picture"), 2)
        self.assertEqual(tracks.tracks(editor.layers, "sound"), 1)
        text = len(editor.layers) - 1
        # на ноутбуке при масштабе 150 % окну доступно около 680 пикселей по высоте
        self.assertLessEqual(editor.minimumSizeHint().height(), 680)
        editor._layer_edited("text", "Смех")
        editor.preview.seek(1.5)
        rects = dict(editor.preview.item_rects())
        self.assertIn(text, rects)
        before = editor.layers[text].x
        editor._dragged(f"layer:{text}", 54, 0)
        self.assertAlmostEqual(editor.layers[text].x, before + 0.1, places=3)
        editor.undo()
        self.assertAlmostEqual(editor.layers[text].x, before, places=3)

        editor.preview.play()  # с дорожками проигрывание доходит до конца
        self.wait(lambda: not editor.preview.playing, 40)
        self.assertGreater(editor.timeline.playhead, 6.0)

        editor.save(replace_original=True)
        self.wait(lambda: not editor.rendering)
        self.assertIn("Готово", editor.status.text())
        self.assertGreater(loudness(clip_file, 1.0), 1000)
        editor.close()
        self.wait(lambda: not editor.reading)

        again = StudioEditor(settings, database, presets, clip_id)
        self.assertEqual(sorted(layer.kind for layer in again.layers), ["image", "sound", "text"])
        self.wait(lambda: str(self.music) in again.preview.sounds)
        again.toggle_mute("main", 0)
        again.toggle_mute("sound", 0)
        self.assertTrue(again.project()["main_muted"])
        # клавиши монтажа работают по месту на клавиатуре, буква раскладки не важна
        before = len(again.segments)
        again.timeline.set_playhead(3.0)
        QApplication.sendEvent(again, QKeyEvent(
            QEvent.Type.KeyPress, ord("Ы"), Qt.KeyboardModifier.NoModifier, 0, 0x53, 0, "ы"))
        self.assertEqual(len(again.segments), before + 1)
        QApplication.sendEvent(again, QKeyEvent(
            QEvent.Type.KeyPress, ord("Я"), Qt.KeyboardModifier.ControlModifier, 0, 0x5A, 0))
        self.assertEqual(len(again.segments), before)
        before = len(again.layers)
        again.timeline.set_playhead(5.0)
        QApplication.sendEvent(again, QKeyEvent(
            QEvent.Type.KeyPress, ord("Е"), Qt.KeyboardModifier.NoModifier, 0, 0x54, 0, "е"))
        added = again.layers[-1]
        self.assertEqual((len(again.layers), added.kind, added.start, added.length),
                         (before + 1, "text", 5.0, 1.0))
        again.undo()
        again.select_layer(0)
        again.delete()
        self.assertEqual(len(again.layers), 2)
        again.close()
        self.wait(lambda: not again.reading)


if __name__ == "__main__":
    unittest.main()
