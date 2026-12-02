import subprocess
import tempfile
import threading
import unittest
from pathlib import Path

import numpy as np

from streamix.analysis import HOP
from streamix.analysis.audio import signals_from_features
from streamix.analysis.sounds import MODEL_PATH, SoundClassifier, SoundModelError
from streamix.analysis.video import signals_from_motion
from streamix.clips.presets import Preset
from streamix.clips.naming import safe_name, stream_date
from streamix.core.database import Database
from streamix.core.environment import find_tool
from streamix.core.settings import Settings
from streamix.detection.events import (
    Event, clip_bounds, find_events, plan_clips, reasons_from_features,
)
from streamix.media.probe import probe
from streamix.pipeline import process_video

FFMPEG = find_tool("ffmpeg")
FFPROBE = find_tool("ffprobe")


def at(seconds):
    return int(seconds / HOP)


class SignalTest(unittest.TestCase):
    def test_loudness_is_relative_to_the_stream(self):
        for base in (-30.0, -14.0):  # тихий и громкий стрим
            loudness = np.full(at(120), base)
            loudness[at(60):at(64)] = base + 13
            signals = signals_from_features(loudness, np.full(at(120), 0.6))
            self.assertGreater(signals.excitement[at(62)], 0.8)
            self.assertEqual(signals.excitement[at(30)], 0)

    def test_silence_gives_nothing(self):
        loudness = np.full(at(30), -100.0)
        loudness[at(10)] = -60
        signals = signals_from_features(loudness, np.zeros(at(30)))
        self.assertEqual(signals.excitement.max() + signals.surprise.max(), 0)

    def test_constant_motion_is_normal(self):
        self.assertEqual(signals_from_motion(np.full(at(60), 25.0)).change.max(), 0)


class SoundSignalTest(unittest.TestCase):
    def features(self, laugh=0.0, speech=0.0):
        loudness = np.full(at(120), -30.0)
        loudness[at(60):at(64)] = -17
        sounds = [{"laugh": 0.0, "shout": 0.0, "speech": 0.0}] * at(120)
        sounds[at(60):at(64)] = [{"laugh": laugh, "shout": 0.0, "speech": speech}] * at(4)
        return signals_from_features(loudness, np.full(at(120), 0.6), sounds)

    def test_loudness_without_human_voice_counts_less(self):
        explosion, talking = self.features(), self.features(speech=0.8)
        self.assertLess(explosion.excitement[at(62)], 0.5 * talking.excitement[at(62)])

    def test_laughter_is_a_signal(self):
        self.assertEqual(self.features(laugh=0.6).laugh[at(62)], 1)


@unittest.skipUnless(MODEL_PATH.is_file(), "модель звуков не скачана")
class SoundModelTest(unittest.TestCase):
    def test_silence_is_not_laughter(self):
        result = SoundClassifier().classify(np.zeros(16000, dtype=np.float32))
        self.assertLess(max(result["laugh"], result["shout"], result["speech"]), 0.1)

    def test_changed_model_is_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            fake = Path(folder) / "yamnet.tflite"
            fake.write_bytes(MODEL_PATH.read_bytes() + b"x")
            with self.assertRaises(SoundModelError):
                SoundClassifier(fake)


class EventTest(unittest.TestCase):
    def pulse(self, *ranges, length=300):
        values = np.zeros(at(length))
        for start, end in ranges:
            values[at(start):at(end)] = 1
        return values

    def test_single_strong_voice_is_enough_but_video_is_not(self):
        voice = find_events({"voice": self.pulse((100, 104))})
        video = find_events({"video": self.pulse((100, 104))})
        both = find_events({"voice": self.pulse((100, 104)), "video": self.pulse((100, 104))})
        self.assertGreaterEqual(voice[0].score, 70)
        self.assertLess(video[0].score - 8, 40)
        self.assertGreater(both[0].score, voice[0].score)

    def test_close_events_become_one_clip(self):
        events = find_events({"voice": self.pulse((100, 103), (105, 108), (200, 203))})
        self.assertEqual(len(events), 2)
        clips = plan_clips(events, np.zeros(0), 300, 40, 15, 30, 6, 4)
        self.assertEqual(len(clips), 2)
        for clip in clips:
            self.assertTrue(15 <= clip.end - clip.start <= 30)
            self.assertLess(clip.start, clip.event.start)
            self.assertGreater(clip.end, clip.event.end)

    def test_overlapping_events_are_not_duplicated(self):
        events = [Event(100, 102, 101, 80, ()), Event(108, 110, 109, 60, ())]
        clips = plan_clips(events, np.zeros(0), 300, 40, 15, 30, 6, 4)
        self.assertEqual([c.event.score for c in clips], [80])

    def test_only_confirmed_events_become_clips(self):
        voice = Event(100, 102, 101, 90, ("voice", "surprise", "video"))
        laugh = Event(200, 202, 201, 60, ("voice", "laugh"))
        clips = plan_clips([voice, laugh], np.zeros(0), 300, 40, 15, 30, 6, 4, True)
        self.assertEqual([c.event for c in clips], [laugh])
        self.assertEqual(len(plan_clips([voice, laugh], np.zeros(0), 300, 40, 15, 30, 6, 4)), 2)

    def test_reasons_of_a_saved_clip(self):
        self.assertEqual(
            reasons_from_features({"laugh_max": 0.9, "voice_max": 0.4, "video_max": 0.1}),
            ["смех", "громкая реакция"],
        )

    def test_threshold(self):
        events = [Event(100, 102, 101, 45, ())]
        self.assertEqual(plan_clips(events, np.zeros(0), 300, 50, 15, 30, 6, 4), [])

    def test_bounds_stay_inside_video(self):
        for event, duration in ((Event(1, 3, 2, 90, ()), 300), (Event(296, 299, 298, 90, ()), 300),
                                (Event(2, 5, 3, 90, ()), 12), (Event(50, 150, 120, 90, ()), 300)):
            start, end = clip_bounds(event, np.zeros(0), duration, 15, 30, 6, 4)
            self.assertGreaterEqual(start, 0)
            self.assertLessEqual(end, duration)
            self.assertAlmostEqual(min(duration, 15), min(end - start, 15))
            self.assertLessEqual(end - start, 33)
            self.assertTrue(start <= event.peak <= end)

    def test_cut_does_not_shorten_below_minimum(self):
        loudness = np.full(at(300), -20.0)
        loudness[at(95.5)] = loudness[at(108.5)] = -60
        start, end = clip_bounds(Event(100, 102, 101, 90, ()), loudness, 300, 15, 30, 6, 4)
        self.assertGreaterEqual(end - start, 15)

    def test_cut_moves_to_quiet_place(self):
        loudness = np.full(at(300), -20.0)
        loudness[at(90)] = -60
        start, _ = clip_bounds(Event(100, 102, 101, 90, ()), loudness, 300, 15, 30, 9, 4)
        self.assertEqual(start, 90.0)


class NamingTest(unittest.TestCase):
    def test_names(self):
        self.assertEqual(safe_name('a/b:c?'), "a_b_c_")
        self.assertEqual(safe_name(" .. "), "Local")
        self.assertEqual(safe_name("con"), "con_")
        self.assertEqual(stream_date(Path("20261127_Clip.mp4")), "2026-11-27")


@unittest.skipUnless(FFMPEG and FFPROBE, "нужны FFmpeg и FFprobe")
class PipelineTest(unittest.TestCase):
    def test_loud_moment_becomes_clip_in_library(self):
        with tempfile.TemporaryDirectory() as name:
            folder = Path(name)
            source = folder / "20261201_test.mp4"
            # 60 с тихого тона и громкий участок с 30-й по 34-ю секунду.
            subprocess.run([
                FFMPEG, "-v", "error", "-f", "lavfi", "-i", "color=size=320x180:rate=10",
                "-f", "lavfi", "-i",
                "aevalsrc=sin(2*PI*800*t)*if(between(t\\,30\\,34)\\,0.8\\,0.03):s=16000",
                "-t", "60", "-pix_fmt", "yuv420p", str(source),
            ], check=True)
            settings = Settings(library_root=str(folder / "library"), require_evidence=False)
            saved = []
            report = process_video(
                FFMPEG, FFPROBE, probe(FFPROBE, source), settings, "Sky", Preset(),
                folder / "library.db", threading.Event(), lambda *_: None, saved.append,
            )
            self.assertEqual(report.saved, 1)
            self.assertEqual(
                saved[0].path,
                folder / "library/Lists/Sky/2026-12-01/Sky_2026-12-01_001.mp4",
            )
            self.assertTrue(saved[0].clip.start < 30 and saved[0].clip.end > 34)
            database = Database(folder / "library.db")
            self.assertEqual(database.clip_count(), 1)
            database.close()

            cancel = threading.Event()
            cancel.set()
            report = process_video(
                FFMPEG, FFPROBE, probe(FFPROBE, source), settings, "Sky", Preset(),
                folder / "library.db", cancel, lambda *_: None, saved.append,
            )
            self.assertTrue(report.cancelled)
            self.assertTrue(saved[0].path.exists())
