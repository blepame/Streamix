"""Самопроверка сборки: `Streamix.exe --selftest отчёт.json`.

Прогоняет внутри самой программы то, что чаще всего ломается при упаковке.
Пользовательские настройки и библиотеку не трогает.
"""

import json
import subprocess
import sys
import tempfile
import threading
import traceback
from pathlib import Path


def _checks(folder: Path):
    from streamix.core.environment import NO_WINDOW, check_ffmpeg

    status = check_ffmpeg()
    yield "ffmpeg", lambda: f"{bool(status.ffmpeg and status.ffprobe)}, nvenc {status.nvenc}"

    def model():
        import numpy as np

        from streamix.analysis.sounds import SoundClassifier

        return str(sorted(SoundClassifier().classify(np.zeros(16000, dtype=np.float32))))

    yield "sound model", model

    def clip():
        from streamix.clips.presets import Preset
        from streamix.core.database import Database
        from streamix.core.settings import Settings
        from streamix.media.probe import probe
        from streamix.pipeline import process_video

        source = folder / "source.mp4"
        subprocess.run(
            [status.ffmpeg, "-v", "error", "-f", "lavfi", "-i", "color=size=640x360:rate=30",
             "-f", "lavfi", "-i",
             "aevalsrc=sin(2*PI*800*t)*if(between(t\\,30\\,34)\\,0.8\\,0.03):s=16000",
             "-t", "60", "-pix_fmt", "yuv420p", str(source)],
            check=True, creationflags=NO_WINDOW,
        )
        report = process_video(
            status.ffmpeg, status.ffprobe, probe(status.ffprobe, source),
            Settings(library_root=str(folder / "library"), require_evidence=False), "Test",
            Preset(), folder / "library.db", threading.Event(), lambda *_: None, lambda _: None,
        )
        database = Database(folder / "library.db")
        row = database.recent_clips()[0]
        database.close()
        return f"saved {report.saved}, thumbnail {bool(row['thumbnail_path'])}"

    yield "analysis and export", clip

    def speech():
        import os

        import numpy as np
        from faster_whisper.vad import get_vad_model

        from streamix.analysis.speech import Transcriber

        get_vad_model()  # файл из пакета и onnxruntime
        import ctranslate2

        # Саму модель сборка не содержит; проверяется, если указана папка с ней.
        model = os.environ.get("STREAMIX_SPEECH_MODEL")
        if not model:
            return f"libraries, ctranslate2 {ctranslate2.__version__}"
        text = Transcriber(Path(model)).text(np.zeros(16000 * 3, dtype=np.float32))
        return f"model works, silence -> {text!r}"

    yield "speech recognition", speech

    def twitch():
        from streamix.sources.twitch import TwitchError, open_stream

        try:
            open_stream("zz_streamix_none_0")
        except TwitchError as error:
            if "неактивна" in str(error):
                return "offline channel detected"
            raise
        return "unexpected stream"

    yield "streamlink", twitch

    def interface():
        from PySide6.QtGui import QImage
        from PySide6.QtWidgets import QApplication

        from streamix.app import ICON_PATH
        from streamix.core.database import Database
        from streamix.core.settings import SettingsManager
        from streamix.ui.audio_out import AudioOutput
        from streamix.ui.main_window import MainWindow
        from streamix.ui.theme import THEMES, apply_theme, chevron

        app = QApplication.instance() or QApplication([])
        for name in THEMES:
            apply_theme(app, name)
            assert not QImage(chevron("down", name)).isNull(), name
        assert not QImage(str(ICON_PATH)).isNull(), "icon"
        database = Database(folder / "ui.db")
        window = MainWindow(SettingsManager(folder / "settings.json"), database)
        window.show()
        for row in range(window.navigation.count()):
            window.navigation.setCurrentRow(row)
            app.processEvents()
        window.close()
        database.close()
        AudioOutput().close()
        return f"{len(THEMES)} themes, all pages, audio device"

    yield "interface", interface


def run(report_file: Path) -> int:
    results = {"frozen": bool(getattr(sys, "frozen", False))}
    failed = 0
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        for name, check in _checks(Path(folder)):
            try:
                results[name] = {"ok": True, "detail": check()}
            except Exception:
                failed += 1
                results[name] = {"ok": False, "detail": traceback.format_exc(limit=6)}
    report_file.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    return 1 if failed else 0
