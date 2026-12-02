"""Распознавание смеха, крика и речи моделью YAMNet (Google), локально."""

import hashlib
import zipfile
from pathlib import Path

import numpy as np

MODEL_PATH = Path(__file__).resolve().parents[2] / "models" / "yamnet.tflite"
# Загружается только проверенный файл: чужая модель может быть так же опасна, как чужой код.
MODEL_SHA256 = "4d8b4a53282dc83ef04e3e7dbc4fbc98082e34e44ed798e16c3a0cdd4c584faf"
WINDOW = 15600  # 0,975 с при 16 кГц

GROUPS = {
    "laugh": ("Laughter", "Baby laughter", "Giggle", "Snicker", "Belly laugh", "Chuckle, chortle"),
    "shout": ("Shout", "Bellow", "Whoop", "Yell", "Children shouting", "Screaming"),
    "speech": ("Speech", "Child speech, kid speaking", "Conversation", "Narration, monologue"),
}


class SoundModelError(Exception):
    pass


class SoundClassifier:
    def __init__(self, path: Path = MODEL_PATH):
        try:
            data = path.read_bytes()
        except OSError as error:
            raise SoundModelError(f"Модель звуков не найдена: {path}") from error
        if hashlib.sha256(data).hexdigest() != MODEL_SHA256:
            raise SoundModelError("Файл модели звуков изменён или повреждён.")
        try:
            from ai_edge_litert.interpreter import Interpreter
        except ImportError as error:
            raise SoundModelError("Не установлена библиотека ai-edge-litert.") from error
        # model_content вместо пути: проверенные байты и есть то, что исполняется.
        self._interpreter = Interpreter(model_content=data, num_threads=4)
        self._interpreter.allocate_tensors()
        details = self._interpreter.get_input_details()[0]
        self._input, self._shape = details["index"], details["shape"]
        self._output = self._interpreter.get_output_details()[0]["index"]
        with zipfile.ZipFile(path) as archive:
            names = archive.read("yamnet_label_list.txt").decode("utf-8").splitlines()
        self._indexes = {
            group: [names.index(label) for label in labels if label in names]
            for group, labels in GROUPS.items()
        }

    def classify(self, samples: np.ndarray) -> dict[str, float]:
        """Вероятности групп для окна 16 кГц моно; короткое окно дополняется тишиной."""
        window = np.zeros(WINDOW, dtype=np.float32)
        part = samples[:WINDOW]
        window[:len(part)] = part
        self._interpreter.set_tensor(self._input, window.reshape(self._shape))
        self._interpreter.invoke()
        scores = self._interpreter.get_tensor(self._output).reshape(-1)
        return {group: float(scores[indexes].max()) for group, indexes in self._indexes.items()}
