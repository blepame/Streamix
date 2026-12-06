import os
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from streamix.clips.exporter import export_clip
from streamix.clips.presets import Preset
from streamix.clips.title import center_y, title_image
from streamix.core.environment import find_tool
from streamix.media.probe import probe
from streamix.ui.frame_controls import FrameControls

app = QApplication.instance() or QApplication([])


class TitleTest(unittest.TestCase):
    def test_empty_title_draws_nothing(self):
        self.assertIsNone(title_image(Preset(title="   ").normalized()))

    def test_title_sits_on_the_seam(self):
        preset = Preset(mode="game_cam", cam_share=0.35, title="x")
        self.assertEqual(center_y(preset), 672)
        self.assertEqual(center_y(Preset(mode="game_cam", cam_on_top=False, title="x")), 1248)
        image = title_image(preset)
        self.assertGreater(image.pixelColor(540, 672).alpha(), 0)
        self.assertEqual(image.pixelColor(540, 300).alpha(), 0)

    def test_controls_keep_typed_title(self):
        controls, seen = FrameControls(), []
        controls.changed.connect(seen.append)
        controls.title.setText("Привет мир ")
        self.assertEqual(seen[-1].title, "Привет мир")
        controls.set_preset(seen[-1])
        self.assertEqual(controls.title.text(), "Привет мир ")
        controls.set_preset(Preset())
        self.assertEqual(controls.title.text(), "")

    def test_export_draws_title_into_video(self):
        ffmpeg, ffprobe = find_tool("ffmpeg", ""), find_tool("ffprobe", "")
        with tempfile.TemporaryDirectory() as name:
            folder = Path(name)
            source, banner_file = folder / "source.mp4", folder / "banner.mp4"
            for path, seconds in ((source, 3), (banner_file, 1)):
                subprocess.run(
                    [ffmpeg, "-v", "error", "-f", "lavfi", "-i",
                     f"color=c=black:s=640x360:r=30:d={seconds}", "-f", "lavfi", "-i",
                     f"sine=d={seconds}", "-shortest", str(path)], check=True)
            from streamix.clips.banner import banner_from_settings
            from streamix.core.settings import Settings
            banner = banner_from_settings(
                Settings(banner_path=str(banner_file), banner_height=10, banner_y=100), ffprobe)
            preset = Preset(mode="game_cam", title="Заголовок клипа")
            for number, advert in enumerate((None, banner)):
                output = folder / f"out{number}.mp4"
                export_clip(ffmpeg, ffprobe, probe(ffprobe, source), 0, 2, output, preset,
                            "software", threading.Event(), banner=advert)
                image = subprocess.run(
                    [ffmpeg, "-v", "error", "-ss", "0.5", "-i", str(output), "-frames:v", "1",
                     "-vf", "crop=600:80:240:632,format=gray", "-f", "rawvideo", "pipe:1"],
                    check=True, capture_output=True).stdout
                self.assertGreater(max(image), 200)  # белая плашка на чёрном видео
            self.assertEqual(list(folder.glob("*.part.*")), [])

    def test_uses_bundled_tiktok_sans(self):
        from streamix.clips.title import FONT, _family
        self.assertTrue(FONT.is_file())
        self.assertEqual(_family(), "TikTok Sans")
        self.assertTrue((FONT.parent / "OFL.txt").is_file())

    def test_picture_instead_of_webcam(self):
        from PySide6.QtGui import QColor, QImage
        from streamix.clips.banner import banner_from_settings
        from streamix.core.settings import Settings
        from streamix.ui.compose import compose, placeholder

        ffmpeg, ffprobe = find_tool("ffmpeg", ""), find_tool("ffprobe", "")
        with tempfile.TemporaryDirectory() as name:
            folder = Path(name)
            picture = folder / "me.png"
            image = QImage(300, 200, QImage.Format.Format_RGB32)
            image.fill(QColor("#e01010"))
            image.save(str(picture))
            preset = Preset(mode="game_cam", cam_image=str(picture)).normalized()
            screen = compose(placeholder(), preset)
            self.assertGreater(screen.pixelColor(270, 100).red(), 200)  # сверху красная картинка
            self.assertLess(screen.pixelColor(270, 100).green(), 60)
            source, banner_file = folder / "source.mp4", folder / "banner.mp4"
            for path, seconds in ((source, 3), (banner_file, 1)):
                subprocess.run(
                    [ffmpeg, "-v", "error", "-f", "lavfi", "-i",
                     f"color=c=blue:s=640x360:r=30:d={seconds}", "-f", "lavfi", "-i",
                     f"sine=d={seconds}", "-shortest", str(path)], check=True)
            banner = banner_from_settings(
                Settings(banner_path=str(banner_file), banner_height=10, banner_y=100), ffprobe)
            for number, (advert, caption) in enumerate(((None, ""), (banner, "Подпись"))):
                output = folder / f"out{number}.mp4"
                export_clip(ffmpeg, ffprobe, probe(ffprobe, source), 0, 2, output,
                            Preset(mode="game_cam", cam_image=str(picture), title=caption),
                            "software", threading.Event(), banner=advert)
                def pixel(x, y):
                    data = subprocess.run(
                        [ffmpeg, "-v", "error", "-ss", "0.5", "-i", str(output), "-frames:v", "1",
                         "-vf", f"crop=1:1:{x}:{y},format=rgb24", "-f", "rawvideo", "pipe:1"],
                        check=True, capture_output=True).stdout
                    return tuple(data)
                red, _green, _blue = pixel(540, 200)
                self.assertGreater(red, 180)       # камера заменена картинкой
                self.assertLess(pixel(540, 1500)[0], 80)  # внизу синяя игра
            result = probe(ffprobe, output)
            self.assertAlmostEqual(result.duration, 2 + 1, delta=0.6)  # длина не растянута картинкой
            self.assertEqual(list(folder.glob("*.part.*")), [])
            picture.unlink()  # файл пропал: клип всё равно делается, камера берётся из кадра
            export_clip(ffmpeg, ffprobe, probe(ffprobe, source), 0, 2, folder / "out9.mp4",
                        Preset(mode="game_cam", cam_image=str(picture)), "software")

    def test_title_duration(self):
        ffmpeg, ffprobe = find_tool("ffmpeg", ""), find_tool("ffprobe", "")
        self.assertEqual(Preset(title_seconds=99).normalized().title_seconds, 60.0)
        self.assertEqual(Preset(title_seconds=-3).normalized().title_seconds, 0.0)
        with tempfile.TemporaryDirectory() as name:
            folder = Path(name)
            source = folder / "source.mp4"
            subprocess.run(
                [ffmpeg, "-v", "error", "-f", "lavfi", "-i", "color=c=blue:s=640x360:r=30:d=4",
                 "-f", "lavfi", "-i", "sine=d=4", "-shortest", str(source)], check=True)

            def green(path, second):  # среднее по полоске на стыке камеры и игры
                data = subprocess.run(
                    [ffmpeg, "-v", "error", "-ss", str(second), "-i", str(path), "-frames:v", "1",
                     "-vf", "crop=300:20:390:662,scale=1:1,format=rgb24", "-f", "rawvideo", "pipe:1"],
                    check=True, capture_output=True).stdout
                return data[1]

            for seconds, early, late in ((0.0, True, True), (1.0, True, False)):
                output = folder / f"t{seconds}.mp4"
                export_clip(ffmpeg, ffprobe, probe(ffprobe, source), 0, 3, output,
                            Preset(mode="game_cam", title="Подпись", title_seconds=seconds),
                            "software")
                self.assertEqual(green(output, 0.4) > 100, early)
                self.assertEqual(green(output, 2.4) > 100, late)

    def test_duration_slider_follows_clip_length(self):
        from PySide6.QtWidgets import QApplication
        from streamix.ui.frame_controls import FrameControls

        QApplication.instance() or QApplication([])
        controls = FrameControls()
        seen = []
        controls.changed.connect(seen.append)
        controls.set_clip_length(24.0)
        self.assertEqual(controls.title_seconds.maximum(), 48)
        self.assertEqual(controls.title_seconds_text.text(), "весь клип")
        controls.title_seconds.setValue(5)
        self.assertEqual(controls.title_seconds_text.text(), "2.5 с")
        self.assertEqual(seen[-1].title_seconds, 2.5)
        controls.set_clip_length(12.0)  # длину клипа сменили: предел ползунка сменился, значение цело
        self.assertEqual(controls.title_seconds.maximum(), 24)
        self.assertEqual(controls.preset.title_seconds, 2.5)
        controls.set_preset(Preset(title_seconds=40.0))  # сохранённое длиннее клипа не обрезается
        self.assertEqual(controls.title_seconds.value(), 80)
        self.assertEqual(controls.preset.title_seconds, 40.0)


if __name__ == "__main__":
    unittest.main()
