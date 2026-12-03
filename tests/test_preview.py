"""Предпросмотр должен показывать то же, что получится в клипе, и проигрываться."""

import importlib.util
import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

import numpy as np

from streamix.clips.banner import Banner
from streamix.clips.exporter import export_clip
from streamix.clips.presets import Preset
from streamix.clips.preview import grab_frame
from streamix.core.environment import find_tool
from streamix.core.settings import SettingsManager
from streamix.media.probe import probe

FFMPEG = find_tool("ffmpeg")
FFPROBE = find_tool("ffprobe")
HAS_QT = importlib.util.find_spec("PySide6") is not None


@unittest.skipUnless(HAS_QT and FFMPEG and FFPROBE, "нужны PySide6 и FFmpeg")
class PreviewTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        cls.app = QApplication.instance() or QApplication([])
        folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        cls.folder = Path(folder.name)
        cls.main = cls.make("main.mp4", "testsrc2=size=640x360:rate=30", 3)
        cls.loud = cls.make("loud.mp4", "testsrc2=size=640x360:rate=30", 2, tone=True)
        cls.ad = cls.make("ad.mp4", "color=lime:size=320x180:rate=30", 1)

    @classmethod
    def make(cls, name, source, seconds, tone=False):
        path = cls.folder / name
        sound = ["-f", "lavfi", "-i", "sine=frequency=440"] if tone else []
        subprocess.run([FFMPEG, "-v", "error", "-f", "lavfi", "-i", source, *sound,
                        "-t", str(seconds), "-pix_fmt", "yuv420p", str(path)], check=True)
        return probe(FFPROBE, path)

    def pixels(self, image):
        from PySide6.QtGui import QImage

        image = image.convertToFormat(QImage.Format.Format_RGB888)
        data = np.frombuffer(image.constBits(), np.uint8)
        return data.reshape(image.height(), image.bytesPerLine())[:, :image.width() * 3]\
            .reshape(image.height(), image.width(), 3).astype(float)

    def exported(self, name, preset, time_, banner=None):
        output = self.folder / name
        export_clip(FFMPEG, FFPROBE, self.main, 0, 3, output, preset, banner=banner)
        raw = subprocess.run(
            [FFMPEG, "-v", "error", "-ss", str(time_), "-i", str(output), "-frames:v", "1",
             "-vf", "scale=540:960", "-pix_fmt", "rgb24", "-f", "rawvideo", "-"],
            capture_output=True, check=True,
        ).stdout
        return np.frombuffer(raw, np.uint8).reshape(960, 540, 3).astype(float)

    def test_preview_matches_exported_clip(self):
        from streamix.ui.compose import compose, image_from_rgb

        source = image_from_rgb(*grab_frame(FFMPEG, self.main, 0.0))
        cases = {
            "crop": Preset(mode="crop", zoom=1.4, x=0.2, y=0.7),
            "region": Preset(mode="crop", crop_left=0.3, crop_width=0.5),
            "cam": Preset(mode="game_cam", cam_left=0.5, cam_top=0.5, cam_width=0.5,
                          cam_height=0.4, cam_on_top=False),
            "fit": Preset(mode="blur", background="#204060", zoom=1.5, x=0.9, y=0.2),
        }
        for name, preset in cases.items():
            shown = self.pixels(compose(source, preset))
            real = self.exported(f"{name}.mp4", preset, 0.0)
            # Различия сжатия и масштабирования дают немного, неверная геометрия — десятки.
            self.assertLess(np.abs(shown - real).mean(), 16, name)

    def test_banner_matches_exported_clip(self):
        from streamix.ui.compose import Placement, compose, image_from_rgb

        preset = Preset(mode="crop")
        banner = Banner(self.ad, width=0.6, height=0.3, x=0.2, y=0.8, moment=0.5)
        source = image_from_rgb(*grab_frame(FFMPEG, self.main, 1.5))
        advert = image_from_rgb(*grab_frame(FFMPEG, self.ad, 0.5))
        shown = self.pixels(compose(source, preset, advert, Placement(0.6, 0.3, 0.2, 0.8)))
        real = self.exported("banner.mp4", preset, 2.0, banner)
        green = lambda p: (p[..., 1] > 180) & (p[..., 0] < 80) & (p[..., 2] < 80)
        both = (green(shown) & green(real)).sum()
        either = (green(shown) | green(real)).sum()
        self.assertGreater(both / either, 0.93)

    def test_live_update_and_playback(self):
        from streamix.ui.compose import Placement
        from streamix.ui.preview import Preview

        widget = Preview(SettingsManager(self.folder / "settings.json"))

        def wait(condition, limit=30):
            started = time.time()
            while not condition():
                self.assertLess(time.time() - started, limit)
                self.app.processEvents()
                time.sleep(0.01)

        # Баннер виден сразу, даже пока видео не выбрано.
        slashed = self.ad.path.as_posix()  # так путь отдаёт диалог выбора файла
        widget.set_banner(slashed, Placement(0.9, 0.4, 0.5, 0.5), 0.5)
        wait(lambda: widget.banner_image is not None and not widget.busy)
        # Тот же файл не читается заново: это замораживало вкладку при каждом открытии.
        widget.set_banner(slashed, Placement(0.8, 0.4, 0.5, 0.5), 0.5)
        self.assertFalse(widget.busy)
        self.assertGreater(self.pixels(widget.canvas)[480, 270][1], 180)
        widget.load(self.main.path)
        wait(lambda: widget.source is not None and not widget.busy)
        # Изменение пресета перерисовывает кадр немедленно, без FFmpeg.
        before = self.pixels(widget.canvas)
        widget.set_preset(Preset(mode="crop", zoom=2.0))
        self.assertGreater(np.abs(self.pixels(widget.canvas) - before).mean(), 5)

        seen = {"clip": 0, "banner": 0}
        widget.player.frame.connect(
            lambda run, main, advert: seen.__setitem__(
                "banner" if advert else "clip", seen["banner" if advert else "clip"] + 1
            )
        )
        widget.time.setValue(0)
        widget.play()
        wait(lambda: seen["banner"] > 5 and seen["clip"] > 40)
        widget.set_preset(Preset(mode="blur"))  # менять пресет можно во время воспроизведения
        self.assertTrue(widget.playing)
        widget.stop()
        self.assertFalse(widget.playing)
        wait(lambda: not widget.busy)

    def test_preview_volume_changes_only_what_is_heard(self):
        from streamix.ui.preview import Player

        heard = []

        class Sink:
            def write(self, data, cancel, depth):
                heard.append(int(np.abs(np.frombuffer(data, np.int16).astype(int)).max()))
                cancel.wait(0.002)

            def close(self):
                pass

        player = Player(Sink)
        self.addCleanup(player.stop)

        def level(volume):
            player.volume = volume
            heard.clear()
            player.start(FFMPEG, self.loud, 0.0, None, 0.5)
            started = time.time()
            while len(heard) < 20:
                self.assertLess(time.time() - started, 20)
                time.sleep(0.01)
            player.stop()
            return max(heard[:20])

        full, half, mute = level(1.0), level(0.5), level(0.0)
        self.assertGreater(full, 2000)
        self.assertAlmostEqual(half / full, 0.5, delta=0.05)
        self.assertEqual(mute, 0)

    def test_windows_audio_device_plays(self):
        import threading

        from streamix.ui.audio_out import AudioError, AudioOutput

        try:
            output = AudioOutput()
        except AudioError as error:
            self.skipTest(str(error))
        started = time.time()
        for _ in range(30):  # секунда тишины в темпе устройства
            output.write(bytes(6400), threading.Event(), 4)
        output.close()
        self.assertTrue(0.6 < time.time() - started < 1.6, time.time() - started)

    def test_slider_follows_playback_and_space_pauses(self):
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest
        from PySide6.QtWidgets import QPushButton, QStackedWidget, QVBoxLayout, QWidget

        from streamix.ui.preview import Preview
        from streamix.ui.viewer import ClipViewer

        settings = SettingsManager(self.folder / "keys.json")
        settings.update(preview_volume=0)

        def wait(condition, limit=30):
            started = time.time()
            while not condition():
                self.assertLess(time.time() - started, limit)
                self.app.processEvents()
                time.sleep(0.01)

        def space(window):
            window.activateWindow()
            self.app.processEvents()
            QTest.keyClick(self.app.focusWidget() or window, Qt.Key.Key_Space)

        # Как страница Presets: предпросмотр в одной из вкладок, фокус на посторонней кнопке.
        window = QWidget()
        layout = QVBoxLayout(window)
        other = QPushButton("другая")
        layout.addWidget(other)
        pages = QStackedWidget()
        widget = Preview(settings)
        pages.addWidget(widget)
        pages.addWidget(QWidget())
        layout.addWidget(pages)
        window.show()
        self.addCleanup(window.close)
        self.addCleanup(widget.stop)
        widget.load(self.main.path, (0.0, 3.0))
        wait(lambda: widget.source is not None and not widget.busy)
        other.setFocus()
        space(window)
        self.assertTrue(widget.playing)
        wait(lambda: widget.time.value() > 300)
        space(window)
        self.assertFalse(widget.playing)
        paused = widget.time.value()
        self.assertGreater(paused, 300)  # ползунок остаётся на месте паузы
        space(window)
        wait(lambda: widget.time.value() > paused)
        wait(lambda: widget.time.value() < paused)  # следующий круг идёт с начала отрезка
        wait(lambda: widget.time.value() < 200)
        space(window)
        pages.setCurrentIndex(1)  # на другой вкладке пробел предпросмотр не запускает
        space(window)
        self.assertFalse(widget.playing)

        viewer = ClipViewer(settings, self.main.path)
        viewer.show()
        self.addCleanup(viewer.reject)
        wait(lambda: viewer.position.value() > 5)
        space(viewer)
        self.assertIsNone(viewer.player.cancel)
        stopped = viewer.position.value()
        space(viewer)
        wait(lambda: viewer.position.value() > stopped)
