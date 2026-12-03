"""Расшифровка речи клипа моделью Whisper (faster-whisper) на процессоре. Бета.

Модель скачивается только после включения функции и проверяется по SHA-256.
Звук никуда не отправляется: всё распознаётся на этом компьютере.
"""

import hashlib
import logging
import os
import subprocess
import threading
import urllib.request
from collections.abc import Callable
from pathlib import Path

import numpy as np

from streamix.core.environment import NO_WINDOW
from streamix.core.update import open_url

log = logging.getLogger(__name__)

REPOSITORY = "Systran/faster-whisper-small"  # лицензия MIT
REVISION = "536b0662742c02347bc0e980a01041f333bce120"
FILES = {  # имя: (размер, SHA-256)
    "config.json": (
        2370,
        "b55496ac7940a7ae47d2c01eab40edfd8701feec1229d9cce3b40014383fb828",
    ),
    "model.bin": (
        483546902,
        "3e305921506d8872816023e4c273e75d2419fb89b24da97b4fe7bce14170d671",
    ),
    "tokenizer.json": (
        2203239,
        "fb7b63191e9bb045082c79fd742a3106a12c99513ab30df4a0d47fa6cb6fd0ab",
    ),
    "vocabulary.txt": (
        459861,
        "34ce3fe1c5041027b3f8d42912270993f986dbc4bb34cf27f951e34a1e453913",
    ),
}
TOTAL_BYTES = sum(size for size, _ in FILES.values())
RATE = 16000


class SpeechError(Exception):
    """Сообщение, понятное пользователю."""


def model_folder(data_dir: Path) -> Path:
    return data_dir / "models" / "whisper-small"


def is_ready(folder: Path) -> bool:
    return all(
        (folder / name).is_file() and (folder / name).stat().st_size == size
        for name, (size, _) in FILES.items()
    )


def download(
    folder: Path, cancel: threading.Event,
    on_progress: Callable[[float], None] | None = None, opener: Callable = open_url,
) -> bool:
    """False, если отменили. Уже скачанные файлы не скачиваются повторно."""
    done = 0
    try:
        folder.mkdir(parents=True, exist_ok=True)
        for name, (size, sha256) in FILES.items():
            target = folder / name
            if target.is_file() and target.stat().st_size == size:
                done += size
                continue
            partial = folder / (name + ".part")
            digest, received = hashlib.sha256(), 0
            url = f"https://huggingface.co/{REPOSITORY}/resolve/{REVISION}/{name}"
            try:
                with opener(url) as response, partial.open("wb") as output:
                    while chunk := response.read(256 * 1024):
                        if cancel.is_set():
                            return False
                        received += len(chunk)
                        if received > size:
                            break
                        digest.update(chunk)
                        output.write(chunk)
                        if on_progress:
                            on_progress((done + received) / TOTAL_BYTES)
                if received != size or digest.hexdigest() != sha256:
                    raise SpeechError("Файл модели скачался повреждённым.")
                os.replace(partial, target)
                done += size
            finally:
                partial.unlink(missing_ok=True)
    except OSError as error:
        log.warning("Скачивание модели речи: %s", error)
        raise SpeechError(f"Не удалось скачать модель: {error}") from error
    return True


def read_audio(ffmpeg: str, path: Path, start: float = 0.0, length: float | None = None):
    command = [ffmpeg, "-v", "error", "-ss", f"{max(start, 0.0):.3f}"]
    if length:
        command += ["-t", f"{length:.3f}"]
    command += ["-i", str(path), "-vn", "-ac", "1", "-ar", str(RATE), "-f", "f32le", "-"]
    result = subprocess.run(command, capture_output=True, timeout=300, creationflags=NO_WINDOW)
    if result.returncode:
        raise SpeechError(result.stderr.decode(errors="replace").strip()[-300:])
    return np.frombuffer(result.stdout, dtype=np.float32)


class Transcriber:
    def __init__(self, folder: Path):
        from faster_whisper import WhisperModel  # тяжёлый импорт только при включённой функции

        self._model = WhisperModel(
            str(folder), device="cpu", compute_type="int8",
            cpu_threads=min(4, os.cpu_count() or 1),
        )

    def text(self, audio) -> str:
        """Пустая строка, если речи нет."""
        if len(audio) < RATE // 2:
            return ""
        # Без этих ограничений модель на шуме без речи повторяет один слог до конца отрывка.
        segments, _ = self._model.transcribe(
            audio, language="ru", beam_size=5, condition_on_previous_text=False,
            temperature=[0.0, 0.4], no_repeat_ngram_size=3, repetition_penalty=1.1,
            vad_filter=True, vad_parameters={"max_speech_duration_s": 15},
            word_timestamps=True, hallucination_silence_threshold=2.0,
        )
        return " ".join(s.text.strip() for s in segments).strip()
