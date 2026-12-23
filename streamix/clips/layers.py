"""Дорожки редактора: звуки, музыка, картинки и текст поверх клипа. Без интерфейса.

Время слоя — по ленте клипа, а не по исходнику: вырезанные куски видео слои не двигают.
Дорожки двух видов со своей нумерацией: картинки и текст (над видео, чем больше номер, тем
выше в кадре) и звуки (под видео). На одной дорожке слои не пересекаются; дорожек сколько
угодно, пустые пропадают.
"""

from dataclasses import asdict, dataclass, fields, replace

KINDS = ("sound", "image", "text")
MIN_LENGTH = 0.2
SOUND_TYPES = (".mp3", ".wav", ".ogg", ".m4a", ".aac", ".flac", ".opus", ".wma")
IMAGE_TYPES = (".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif")


@dataclass(frozen=True)
class Layer:
    kind: str            # sound, image или text
    start: float         # с какой секунды клипа
    length: float
    track: int = 0       # номер дорожки среди своих: картинок или звуков
    muted: bool = False  # дорожка выключена: не слышно или не видно
    path: str = ""       # файл звука или картинки
    text: str = ""
    offset: float = 0.0  # с какой секунды файла звука
    full: float = 0.0    # длина файла звука
    volume: float = 1.0
    fade_in: float = 0.0
    fade_out: float = 0.0
    x: float = 0.5       # где середина картинки или надписи, доли кадра
    y: float = 0.5
    size: float = 0.5    # картинка: доля ширины кадра; текст: во сколько раз крупнее обычного

    @property
    def group(self) -> str:
        return "sound" if self.kind == "sound" else "picture"

    @property
    def end(self) -> float:
        return self.start + self.length

    def normalized(self) -> "Layer":
        def within(value, low, high):
            return round(min(max(float(value), low), high), 4)

        length = max(float(self.length), MIN_LENGTH)
        offset = max(float(self.offset), 0.0)
        if self.kind == "sound" and self.full:
            offset = min(offset, max(self.full - MIN_LENGTH, 0.0))
            length = min(length, self.full - offset)
        smallest, largest = (0.4, 3.0) if self.kind == "text" else (0.05, 2.0)
        return replace(
            self, start=within(self.start, 0.0, 1e6), length=round(length, 4),
            offset=round(offset, 4), track=max(int(self.track), 0),
            volume=within(self.volume, 0.0, 2.0),
            fade_in=within(self.fade_in, 0.0, length), fade_out=within(self.fade_out, 0.0, length),
            x=within(self.x, 0.0, 1.0), y=within(self.y, 0.0, 1.0),
            size=within(self.size, smallest, largest),
        )


Layers = tuple[Layer, ...]


def from_dicts(items) -> Layers:
    """Слои из сохранённого проекта; незнакомые поля и виды пропускаются."""
    known = {field.name for field in fields(Layer)}
    result = []
    for item in items or ():
        layer = Layer(**{key: value for key, value in item.items() if key in known})
        if layer.kind in KINDS:
            result.append(layer.normalized())
    return compact(tuple(result))


def to_dicts(layers: Layers) -> list[dict]:
    return [asdict(layer) for layer in layers]


def tracks(layers: Layers, group: str) -> int:
    """Сколько дорожек вида group: sound или picture."""
    return max((layer.track for layer in layers if layer.group == group), default=-1) + 1


def compact(layers: Layers) -> Layers:
    """Убирает пустые дорожки."""
    used = sorted({(layer.group, layer.track) for layer in layers})
    order, counts = {}, {}
    for group, track in used:
        order[group, track] = counts.get(group, 0)
        counts[group] = order[group, track] + 1
    return tuple(replace(layer, track=order[layer.group, layer.track]) for layer in layers)


def _settle(others: Layers, layer: Layer) -> Layer:
    """Ставит на нужную дорожку, а если место занято — на первую свободную дальше.

    Слой слушается выключателя той дорожки, на которую попал.
    """
    mates = [other for other in others if other.group == layer.group]
    track = layer.track
    while any(other.track == track and other.start < layer.end - 1e-3
              and layer.start < other.end - 1e-3 for other in mates):
        track += 1
    muted = next((other.muted for other in mates if other.track == track), layer.muted)
    return replace(layer, track=track, muted=muted)


def add(layers: Layers, layer: Layer) -> tuple[Layers, int]:
    """(слои вместе с новым, его номер)."""
    layer = _settle(layers, layer.normalized())
    return compact(layers + (layer,)), len(layers)


def change(layers: Layers, number: int, **values) -> Layers:
    """Слой с новыми значениями; если он теперь налезает на соседа, уходит на другую дорожку."""
    layer = replace(layers[number], **values).normalized()
    layer = _settle(layers[:number] + layers[number + 1:], layer)
    return compact(layers[:number] + (layer,) + layers[number + 1:])


def toggle_mute(layers: Layers, group: str, track: int) -> Layers:
    """Выключает или включает дорожку целиком."""
    mine = [layer for layer in layers if layer.group == group and layer.track == track]
    muted = not all(layer.muted for layer in mine)
    return tuple(replace(layer, muted=muted) if layer in mine else layer for layer in layers)


def trim(layers: Layers, number: int, left: bool, moment: float) -> Layers:
    """Край слоя тянут мышью. У звука левый край пропускает начало файла, а не сдвигает его."""
    layer = layers[number]
    mates = [other for other in layers
             if other.group == layer.group and other.track == layer.track and other is not layer]
    if left:
        floor = max((o.end for o in mates if o.end <= layer.start + 1e-3), default=0.0)
        if layer.kind == "sound":
            floor = max(floor, layer.start - layer.offset)
        start = min(max(moment, floor), layer.end - MIN_LENGTH)
        offset = layer.offset + (start - layer.start) if layer.kind == "sound" else 0.0
        return change(layers, number, start=start, length=layer.end - start, offset=offset)
    ceiling = min((o.start for o in mates if o.start >= layer.end - 1e-3), default=1e6)
    return change(layers, number, length=max(min(moment, ceiling) - layer.start, MIN_LENGTH))


def split(layers: Layers, number: int, moment: float) -> Layers:
    layer = layers[number]
    head = moment - layer.start
    if head < MIN_LENGTH or layer.end - moment < MIN_LENGTH:
        return layers
    first = replace(layer, length=head, fade_out=0.0).normalized()
    second = replace(
        layer, start=moment, length=layer.length - head, fade_in=0.0,
        offset=layer.offset + head if layer.kind == "sound" else 0.0).normalized()
    return layers[:number] + (first, second) + layers[number + 1:]


def remove(layers: Layers, number: int) -> Layers:
    return compact(layers[:number] + layers[number + 1:])


def visible(layers: Layers, moment: float) -> list[tuple[int, Layer]]:
    """Картинки и надписи в эту секунду клипа, снизу вверх."""
    found = [(number, layer) for number, layer in enumerate(layers)
             if layer.kind != "sound" and not layer.muted
             and layer.start - 1e-3 <= moment < layer.end]
    return sorted(found, key=lambda item: item[1].track)


def gain(layer: Layer, inside: float) -> float:
    """Громкость звука на секунде inside от его начала, с учётом затуханий."""
    value = layer.volume
    if layer.fade_in:
        value *= min(max(inside / layer.fade_in, 0.0), 1.0)
    if layer.fade_out:
        value *= min(max((layer.length - inside) / layer.fade_out, 0.0), 1.0)
    return value
