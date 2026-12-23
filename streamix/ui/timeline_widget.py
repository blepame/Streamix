"""Таймлайн редактора: кадры и звуковая дорожка тех кусков, что идут в клип.

Куски стоят вплотную, как после удаления со сдвигом в монтажных программах. Края тянутся мышью,
щелчок ставит указатель, Ctrl + колесо меняет масштаб, колесо листает.

Как в монтажных программах: слева названия дорожек и выключатели, над основным видео —
дорожки картинок и текста (V2, V3…), под ним — звуки (A1, A2…). Слои тянутся мышью по времени
и между дорожками своего вида, края подрезаются. Файлы можно бросать прямо из проводника.
"""

from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPalette, QPen, QPolygonF
from PySide6.QtWidgets import QSizePolicy, QWidget

from streamix.clips import layers as tracks
from streamix.clips import timeline
from streamix.ui.theme import readable_on

RULER, VIDEO, WAVE = 22, 56, 40
MARGIN, GRIP = 8, 7
PEAK_STEP = 0.05  # секунд звука на один столбик
ROW, ROWS_SHOWN = 26, 3  # высота дорожки и сколько их каждого вида видно без прокрутки
HEADER = 168             # колонка с названиями дорожек
LEFT = HEADER + MARGIN   # с этого пикселя идёт время
NAMES = {"picture": "Изображение", "sound": "Звук"}
SNAP = 8                 # пикселей: на таком расстоянии края липнут друг к другу


def block_colors(palette: QPalette, strength: int) -> tuple[QColor, QColor]:
    """(заливка блока на дорожке, цвет подписи на нём), читаемые в любой теме.

    strength — насколько блок окрашен в цвет темы, 0..255.
    """
    role = QPalette.ColorRole
    accent, base = palette.color(role.Highlight), palette.color(role.Base)
    share = strength / 255
    mixed = QColor(*(round(a * share + b * (1 - share)) for a, b in zip(
        (accent.red(), accent.green(), accent.blue()), (base.red(), base.green(), base.blue()))))
    ink = readable_on(mixed.name(), palette.color(role.WindowText).name(),
                      palette.color(role.HighlightedText).name(), "#ffffff", "#000000")
    return mixed, QColor(ink)


class TimelineWidget(QWidget):
    seeked = Signal(float)                  # указатель переставили (время на ленте клипа)
    released = Signal()                     # мышь отпустили: указатель больше не тянут
    selected = Signal(int)
    edge_moved = Signal(int, bool, float)   # кусок, левый ли край, новое время в исходнике
    peeked = Signal(float)                  # во время подрезки: какой кадр исходника показать
    layer_selected = Signal(int)            # номер слоя или -1
    layers_changed = Signal(object)         # слои после переноса или подрезки мышью
    files_dropped = Signal(object, float, int, int)  # пути, секунда, дорожки картинок и звука
    mute_toggled = Signal(str, int)         # main, picture или sound и номер дорожки
    special_selected = Signal(str)          # title или banner
    special_moved = Signal(str, float, float)  # что, новое начало и длина после мыши

    def __init__(self):
        super().__init__()
        self.segments: timeline.Segments = ()
        self.low, self.high = 0.0, 0.0
        self.playhead = 0.0
        self.current = -1
        self.zoom = 1.0
        self.offset = 0.0          # с какой секунды ленты начинается видимая часть
        self.thumbs: list = []     # (секунда исходника, QImage)
        self.peaks = None          # громкость 0..1 по отрезкам PEAK_STEP от low
        self._drag = None          # (кусок, левый, x, край, куски до начала, масштаб)
        self._scrubbing = False
        self.layers: tracks.Layers = ()
        self.current_layer = -1
        self.main_muted = False
        self.special: dict = {}  # title/banner: (начало, длина, подпись, можно ли тянуть края)
        self.current_special = ""
        self._special_drag = None  # (что, часть, x, было, масштаб)
        self.video_height, self.wave_height, self.row, self.rows_shown = VIDEO, WAVE, ROW, ROWS_SHOWN
        self._scroll = {"picture": 0, "sound": 0}  # с какой дорожки видны
        self._layer_drag = None    # (номер, что тянут, x, y, слои до начала, масштаб)
        self.setAcceptDrops(True)
        self._resize_rows()
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setMouseTracking(True)

    def set_compact(self, compact: bool) -> None:
        """Низкий экран: дорожки тоньше и меньше на виду, остальные листаются колесом."""
        sizes = (44, 26, 22, 2) if compact else (VIDEO, WAVE, ROW, ROWS_SHOWN)
        if sizes != (self.video_height, self.wave_height, self.row, self.rows_shown):
            self.video_height, self.wave_height, self.row, self.rows_shown = sizes
            self._resize_rows()
            self.update()

    def set_special(self, special: dict, current: str) -> None:
        """Заголовок и баннер: у каждого своя строка, пока он есть."""
        self.special, self.current_special = special, current if current in special else ""
        self._resize_rows()
        self.update()

    def special_box(self, name: str) -> QRectF:
        start, size, _text, _edges = self.special[name]
        top = RULER if name == "banner" else self._picture_bottom()
        return QRectF(self._x(start), top + 1, max(size * self._scale(), 4), self.row - 3)

    def _special_at(self, x: float, y: float) -> tuple[str, str] | None:
        if x < HEADER:
            return None
        for name in self.special:
            box = self.special_box(name)
            if box.adjusted(-2, 0, 2, 0).contains(x, y):
                grip = min(GRIP, box.width() / 3)
                part = ("left" if x - box.left() <= grip
                        else "right" if box.right() - x <= grip else "body")
                if not self.special[name][3] or (name == "banner" and part == "left"):
                    part = "body"
                return name, part
        return None

    def _picture_top(self) -> float:
        return RULER + (self.row if "banner" in self.special else 0)

    def _picture_bottom(self) -> float:
        return self._picture_top() + self._rows("picture") * self.row

    def set_layers(self, layers: tracks.Layers, current: int) -> None:
        self.layers, self.current_layer = layers, current
        self._resize_rows()
        self.update()

    def select_video(self, number: int) -> None:
        self.current = number
        self.update()

    def _rows(self, group: str) -> int:
        """Сколько строк этого вида на экране. Одна всегда свободна: в неё бросают новое."""
        return min(tracks.tracks(self.layers, group) + 1, self.rows_shown)

    def _hidden(self, group: str) -> int:
        return max(tracks.tracks(self.layers, group) + 1 - self.rows_shown, 0)

    def _resize_rows(self) -> None:
        for group in self._scroll:
            self._scroll[group] = min(self._scroll[group], self._hidden(group))
        self.setFixedHeight(int(self._sound_top() + self._rows("sound") * self.row + 2))

    def _main_top(self) -> float:
        return self._picture_bottom() + (self.row if "title" in self.special else 0)

    def _sound_top(self) -> float:
        return self._main_top() + self.video_height + self.wave_height + 2

    def _row_top(self, group: str, track: int) -> float:
        place = track - self._scroll[group]
        if group == "picture":  # первая дорожка прижата к видео, следующие — выше
            return self._picture_bottom() - (place + 1) * self.row
        return self._sound_top() + place * self.row

    def _area(self, group: str) -> QRectF:
        top = self._picture_top() if group == "picture" else self._sound_top()
        return QRectF(0, top, self.width(), self._rows(group) * self.row)

    def _track_at(self, y: float) -> tuple[str, int] | None:
        """(вид, дорожка) под этой высотой или None, если это видео или линейка."""
        for group in ("picture", "sound"):
            area = self._area(group)
            if area.top() <= y < area.bottom():
                place = int((y - area.top()) // self.row)
                if group == "picture":
                    place = self._rows(group) - 1 - place
                return group, self._scroll[group] + place
        return None

    def mute_box(self, group: str, track: int) -> QRectF:
        """Кнопка «M» в названии дорожки."""
        if group == "main":
            return QRectF(HEADER - 30, self._main_top() + (self.video_height + self.wave_height) / 2 - 11, 22, 22)
        return QRectF(HEADER - 30, self._row_top(group, track) + 3, 22, self.row - 6)

    def _mute_at(self, x: float, y: float) -> tuple[str, int] | None:
        if x >= HEADER:
            return None
        if self.mute_box("main", 0).contains(x, y):
            return "main", 0
        found = self._track_at(y)
        if (found and found[1] < tracks.tracks(self.layers, found[0])
                and self.mute_box(*found).contains(x, y)):
            return found
        return None

    def layer_box(self, number: int) -> QRectF:
        layer = self.layers[number]
        return QRectF(self._x(layer.start), self._row_top(layer.group, layer.track) + 1,
                      layer.length * self._scale(), self.row - 3)

    def _layer_at(self, x: float, y: float) -> tuple[int, str] | None:
        """(номер слоя, что под мышью: left, right или body)."""
        if x < HEADER or not self._track_at(y):
            return None
        for number in range(len(self.layers)):
            box = self.layer_box(number)
            if box.adjusted(-2, 0, 2, 0).contains(x, y):
                grip = min(GRIP, box.width() / 3)
                part = ("left" if x - box.left() <= grip
                        else "right" if box.right() - x <= grip else "body")
                return number, part
        return None

    def _snap(self, moment: float, skip: int) -> float:
        points = [0.0, self.playhead, timeline.length(self.segments)]
        for number, layer in enumerate(self.layers):
            if number != skip:
                points += [layer.start, layer.end]
        near = min(points, key=lambda point: abs(point - moment))
        return near if abs(near - moment) * self._scale() <= SNAP else moment

    def set_segments(self, segments: timeline.Segments) -> None:
        self.segments = segments
        self.current = min(self.current, len(segments) - 1)
        self.playhead = min(self.playhead, timeline.length(segments))
        self.update()

    def set_media(self, thumbs: list, peaks) -> None:
        self.thumbs, self.peaks = thumbs, peaks
        self.update()

    def set_playhead(self, moment: float) -> None:
        self.playhead = min(max(moment, 0.0), timeline.length(self.segments))
        visible = self._usable() / self._scale()
        if not self.offset <= self.playhead <= self.offset + visible:
            self.offset = max(self.playhead - visible * 0.1, 0.0)
        self.update()

    # --- геометрия

    def _usable(self) -> float:
        return max(self.width() - LEFT - MARGIN, 1)

    def _scale(self) -> float:
        """Пикселей в секунде. Справа остаётся место, чтобы растянуть клип мышью."""
        if self._drag:
            return self._drag[5]
        return self._usable() * 0.9 * self.zoom / max(timeline.length(self.segments), 1.0)

    def _x(self, moment: float) -> float:
        return LEFT + (moment - self.offset) * self._scale()

    def _moment(self, x: float) -> float:
        return self.offset + (x - LEFT) / self._scale()

    def boxes(self) -> list[tuple[float, float]]:
        """(левый, правый) край каждого куска в пикселях."""
        result, passed = [], 0.0
        for start, end in self.segments:
            result.append((self._x(passed), self._x(passed + end - start)))
            passed += end - start
        return result

    def _edge_at(self, x: float, y: float) -> tuple[int, bool] | None:
        if x < HEADER or not self._main_top() <= y < self._sound_top():
            return None
        for number, (left, right) in enumerate(self.boxes()):
            if abs(x - right) <= GRIP and x <= right:
                return number, False
            if abs(x - left) <= GRIP and x >= left:
                return number, True
        return None

    # --- мышь

    def mousePressEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton or not self.segments:
            return
        x, y = event.position().x(), event.position().y()
        if x < HEADER:
            switch = self._mute_at(x, y)
            if switch:
                self.mute_toggled.emit(*switch)
            return
        special = self._special_at(x, y)
        if special:
            name, part = special
            self._special_drag = (name, part, x, self.special[name], self._scale())
            self.current, self.current_layer, self.current_special = -1, -1, name
            self.special_selected.emit(name)
            self.update()
            return
        found = self._layer_at(x, y)
        if found:
            number, part = found
            self._layer_drag = (number, part, x, y, self.layers, self._scale())
            self.current, self.current_layer = -1, number
            self.layer_selected.emit(number)
            self.update()
            return
        if self._track_at(y):  # пустое место дорожек
            if self.current_layer >= 0:
                self.current_layer = -1
                self.layer_selected.emit(-1)
            self._scrubbing = True
            self._scrub(x)
            return
        edge = self._edge_at(x, y)
        if edge:
            number, left = edge
            value = self.segments[number][0 if left else 1]
            self._drag = (number, left, x, value, self.segments, self._scale())
            self._select(number)
            return
        if self._main_top() <= y < self._sound_top():
            for number, (left, right) in enumerate(self.boxes()):
                if left <= x < right:
                    self._select(number)
        self._scrubbing = True
        self._scrub(x)

    def mouseMoveEvent(self, event):
        x = event.position().x()
        if self._special_drag:
            self._drag_special(x)
        elif self._layer_drag:
            self._drag_layer(x, event.position().y())
        elif self._drag:
            number, left, origin, value, before, scale = self._drag
            moved = value + (x - origin) / scale
            self.segments = timeline.move_edge(before, number, left, moved, self.low, self.high)
            self.peeked.emit(self.segments[number][0 if left else 1])
            self.update()
        elif self._scrubbing:
            self._scrub(x)
        else:
            y = event.position().y()
            if x < HEADER:
                switch = self._mute_at(x, y)
                what = "Скрыть дорожку" if switch and switch[0] == "picture" else "Выключить звук"
                self.setToolTip(what if switch else "")
                self.setCursor(Qt.CursorShape.PointingHandCursor if switch
                               else Qt.CursorShape.ArrowCursor)
                return
            self.setToolTip("")
            found = self._special_at(x, y) or self._layer_at(x, y)
            if found:
                cursor = (Qt.CursorShape.OpenHandCursor if found[1] == "body"
                          else Qt.CursorShape.SizeHorCursor)
            else:
                cursor = (Qt.CursorShape.SizeHorCursor if self._edge_at(x, y)
                          else Qt.CursorShape.ArrowCursor)
            self.setCursor(cursor)

    def _drag_special(self, x: float) -> None:
        name, part, origin, before, scale = self._special_drag
        if abs(x - origin) < 3 and self.special[name] == before:
            return
        start, size, text, edges = before
        moved, total = (x - origin) / scale, timeline.length(self.segments)
        end = start + size
        if part == "body":
            limit = total if name == "banner" else max(total - size, 0.0)
            start = min(max(self._snap(start + moved, -1), 0.0), limit)
        elif part == "left":
            start = min(max(self._snap(start + moved, -1), 0.0), end - 0.5)
            size = end - start
        else:
            end = self._snap(end + moved, -1)
            if name == "title":
                end = min(end, total)
            size = max(end - start, 0.5)
        self.special[name] = (start, size, text, edges)
        self.update()

    def _drag_layer(self, x: float, y: float) -> None:
        number, part, origin_x, origin_y, before, scale = self._layer_drag
        if abs(x - origin_x) < 3 and abs(y - origin_y) < 3 and self.layers == before:
            return  # простой щелчок ничего не двигает
        layer, moved = before[number], (x - origin_x) / scale
        self.layers = before
        if part == "body":
            start = self._snap(layer.start + moved, number)
            if start == layer.start + moved:  # к соседу может прилипнуть и правый край
                end = self._snap(layer.end + moved, number)
                start = end - layer.length
            rows = round((y - origin_y) / self.row)
            track = max(layer.track + (-rows if layer.group == "picture" else rows), 0)
            self.layers = tracks.change(before, number, start=start, track=track)
        else:
            left = part == "left"
            edge = (layer.start if left else layer.end) + moved
            self.layers = tracks.trim(before, number, left, self._snap(edge, number))
        self._resize_rows()
        self.update()

    def mouseReleaseEvent(self, event):
        if self._special_drag:
            name, _part, _x, before, _scale = self._special_drag
            self._special_drag = None
            if self.special[name] != before:
                start, size = self.special[name][:2]
                self.special[name] = before
                self.special_moved.emit(name, start, size)
        if self._layer_drag:
            before = self._layer_drag[4]
            self._layer_drag = None
            if self.layers != before:
                after, self.layers = self.layers, before
                self.layers_changed.emit(after)
        if self._drag:
            number, left, _x, _value, before, _scale = self._drag
            value = self.segments[number][0 if left else 1]
            self._drag, self.segments = None, before
            self.edge_moved.emit(number, left, value)
            self.update()
        if self._scrubbing:
            self._scrubbing = False
            self.released.emit()

    def wheelEvent(self, event):
        steps = event.angleDelta().y() / 120
        found = self._track_at(event.position().y())
        if (found and self._hidden(found[0])
                and not event.modifiers() & Qt.KeyboardModifier.ControlModifier):
            group = found[0]  # колесо над дорожками листает их, а не время
            step = 1 if (steps > 0) == (group == "picture") else -1
            self._scroll[group] = min(max(self._scroll[group] + step, 0), self._hidden(group))
            self.update()
            event.accept()
            return
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            anchor = self._moment(event.position().x())
            self.zoom = min(max(self.zoom * 1.25 ** steps, 1.0), 20.0)
            self.offset = max(anchor - (event.position().x() - LEFT) / self._scale(), 0.0)
        else:
            step = self._usable() / self._scale() * 0.1
            self.offset = max(self.offset - steps * step, 0.0)
        if self.zoom == 1.0:
            self.offset = 0.0
        self.update()
        event.accept()

    # --- файлы из проводника

    @staticmethod
    def _files(event) -> list[str]:
        known = tracks.SOUND_TYPES + tracks.IMAGE_TYPES
        return [url.toLocalFile() for url in event.mimeData().urls()
                if url.isLocalFile() and Path(url.toLocalFile()).suffix.lower() in known]

    def dragEnterEvent(self, event):
        if self._files(event):
            event.acceptProposedAction()

    def dragMoveEvent(self, event):
        if self._files(event):
            event.acceptProposedAction()

    def dropEvent(self, event):
        files = self._files(event)
        if not files:
            return
        event.acceptProposedAction()
        x, y = event.position().x(), event.position().y()
        moment = self._snap(max(self._moment(x), 0.0), -1)
        found = self._track_at(y)
        group, track = found if found else ("", 0)
        self.files_dropped.emit(files, max(moment, 0.0), track if group == "picture" else 0,
                                track if group == "sound" else 0)

    def _scrub(self, x: float) -> None:
        self.set_playhead(self._moment(x))
        self.seeked.emit(self.playhead)

    def _select(self, number: int) -> None:
        self.current = number
        self.selected.emit(number)
        self.update()

    # --- рисование

    def paintEvent(self, _event):
        palette = self.palette()
        role = QPalette.ColorRole
        text, accent = palette.color(role.WindowText), palette.color(role.Highlight)
        painter = QPainter(self)
        painter.fillRect(self.rect(), palette.color(role.Base))
        total = timeline.length(self.segments)
        scale = self._scale()
        step = next((s for s in (1, 2, 5, 10, 15, 30, 60, 120, 300) if s * scale >= 56), 600)
        painter.save()
        painter.setClipRect(QRectF(HEADER, 0, self.width() - HEADER, self.height()))
        painter.setPen(QPen(text, 1))
        moment = int(self.offset // step) * step
        while self._x(moment) < self.width():
            x = self._x(moment)
            painter.drawLine(QPointF(x, RULER - 5), QPointF(x, RULER))
            painter.drawText(QPointF(x + 3, RULER - 8), f"{int(moment) // 60}:{int(moment) % 60:02}")
            moment += step
        shade = QColor(accent)
        shade.setAlpha(70)
        top = self._main_top()
        for number, ((left, right), (start, end)) in enumerate(zip(self.boxes(), self.segments)):
            if right < HEADER or left > self.width():
                continue
            box = QRectF(left, top, max(right - left - 1, 1), self.video_height + self.wave_height)
            painter.fillRect(box, palette.color(role.Button))
            painter.save()
            painter.setClipRect(box, Qt.ClipOperation.IntersectClip)
            self._paint_thumbs(painter, box, start, scale)
            if self.main_muted:
                painter.setOpacity(0.25)
            self._paint_wave(painter, box, start, scale, accent)
            painter.setOpacity(1.0)
            if number == self.current:
                painter.fillRect(box, shade)
            painter.restore()
            painter.setPen(QPen(accent if number == self.current else palette.color(role.Mid), 2))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(box.adjusted(1, 1, -1, -1), 3, 3)
        self._paint_layers(painter, palette)
        self._paint_special(painter, palette)
        head = self._x(min(self.playhead, total))
        painter.setPen(QPen(text, 2))
        painter.drawLine(QPointF(head, 0), QPointF(head, self.height()))
        painter.setBrush(text)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawPolygon(QPolygonF([
            QPointF(head - 5, 0), QPointF(head + 5, 0), QPointF(head, 8),
        ]))
        painter.restore()
        self._paint_headers(painter, palette)

    def _paint_special(self, painter, palette: QPalette) -> None:
        role = QPalette.ColorRole
        text, accent = palette.color(role.WindowText), palette.color(role.Highlight)
        for name, (_start, _size, caption, _edges) in self.special.items():
            box = self.special_box(name)
            fill, ink = block_colors(palette, 160 if name == "title" else 90)
            painter.setBrush(fill)
            chosen = name == self.current_special
            painter.setPen(QPen(text if chosen else accent, 2 if chosen else 1))
            painter.drawRoundedRect(box, 3, 3)
            inner = box.adjusted(6, 0, -4, 0)
            painter.setPen(ink)
            painter.drawText(inner, Qt.AlignmentFlag.AlignVCenter, painter.fontMetrics().elidedText(
                caption, Qt.TextElideMode.ElideRight, max(int(inner.width()), 0)))

    def _paint_headers(self, painter, palette: QPalette) -> None:
        role = QPalette.ColorRole
        text, line = palette.color(role.WindowText), palette.color(role.Mid)
        painter.fillRect(QRectF(0, 0, HEADER, self.height()), palette.color(role.Window))
        minutes, seconds = divmod(int(self.playhead), 60)
        frames = int(self.playhead % 1 * 30)
        painter.setPen(palette.color(role.Highlight))
        painter.drawText(QRectF(8, 0, HEADER, RULER), Qt.AlignmentFlag.AlignVCenter,
                         f"{minutes:02}:{seconds:02}:{frames:02}")

        def header(top: float, height: float, code: str, name: str, group=None, track=0,
                   muted=False) -> None:
            painter.setPen(QPen(line, 1))
            painter.drawLine(QPointF(0, top), QPointF(self.width(), top))
            painter.setPen(text)
            painter.drawText(QRectF(8, top, 28, height), Qt.AlignmentFlag.AlignVCenter, code)
            painter.drawText(QRectF(38, top, HEADER - 70, height),
                             Qt.AlignmentFlag.AlignVCenter, name)
            if group is None:
                return
            box = self.mute_box(group, track)
            painter.setPen(QPen(line, 1))
            painter.setBrush(palette.color(role.Highlight if muted else role.Button))
            painter.drawRoundedRect(box, 3, 3)
            painter.setPen(palette.color(role.HighlightedText if muted else role.ButtonText))
            painter.drawText(box, Qt.AlignmentFlag.AlignCenter, "M")

        for group, letter, first in (("picture", "V", 2), ("sound", "A", 1)):
            count = tracks.tracks(self.layers, group)
            for place in range(self._rows(group)):
                track = self._scroll[group] + place
                used = track < count
                muted = used and all(layer.muted for layer in self.layers
                                     if layer.group == group and layer.track == track)
                header(self._row_top(group, track), self.row, f"{letter}{track + first}",
                       NAMES[group], group if used else None, track, muted)
        header(self._main_top(), self.video_height + self.wave_height, "V1", "Основная", "main", 0, self.main_muted)
        if "banner" in self.special:
            header(RULER, self.row, "B", "Баннер")
        if "title" in self.special:
            header(self._picture_bottom(), self.row, "T", "Заголовок")
        painter.setPen(QPen(line, 1))
        painter.drawLine(QPointF(HEADER, 0), QPointF(HEADER, self.height()))

    def _paint_layers(self, painter, palette: QPalette) -> None:
        role = QPalette.ColorRole
        text, accent = palette.color(role.WindowText), palette.color(role.Highlight)
        for group, hint in (("picture", "Перетащите сюда картинку; T — текст на месте указателя"),
                            ("sound", "Перетащите сюда звук или музыку")):
            painter.save()
            painter.setClipRect(self._area(group), Qt.ClipOperation.IntersectClip)
            if not tracks.tracks(self.layers, group):
                painter.setPen(palette.color(role.PlaceholderText))
                painter.drawText(QRectF(LEFT, self._row_top(group, 0), self._usable(), self.row),
                                 Qt.AlignmentFlag.AlignVCenter, hint)
            for number, layer in enumerate(self.layers):
                if layer.group != group:
                    continue
                box = self.layer_box(number)
                painter.setOpacity(0.35 if layer.muted else 1.0)
                fill, ink = block_colors(
                    palette, {"sound": 60, "image": 110, "text": 160}[layer.kind])
                painter.setBrush(fill)
                chosen = number == self.current_layer
                painter.setPen(QPen(text if chosen else accent, 2 if chosen else 1))
                painter.drawRoundedRect(box, 3, 3)
                name = layer.text if layer.kind == "text" else Path(layer.path).name
                inner = box.adjusted(6, 0, -4, 0)
                painter.setPen(ink)
                painter.drawText(
                    inner, Qt.AlignmentFlag.AlignVCenter, painter.fontMetrics().elidedText(
                        name, Qt.TextElideMode.ElideRight, max(int(inner.width()), 0)))
            painter.setOpacity(1.0)
            painter.restore()

    def _paint_thumbs(self, painter, box: QRectF, start: float, scale: float) -> None:
        if not self.thumbs:
            return
        width = self.video_height * 16 / 9
        x = box.left()
        x += max(int(-x // width), 0) * width  # невидимое слева не рисуется
        while x < min(box.right(), self.width()):
            source = start + (x - box.left() + width / 2) / scale
            image = min(self.thumbs, key=lambda item: abs(item[0] - source))[1]
            painter.drawImage(QRectF(x, box.top(), width, self.video_height), image)
            x += width

    def _paint_wave(self, painter, box: QRectF, start: float, scale: float, color: QColor) -> None:
        if self.peaks is None or not len(self.peaks):
            return
        middle = box.top() + self.video_height + self.wave_height / 2
        painter.setPen(QPen(color, 1))
        for x in range(int(max(box.left(), 0)), int(min(box.right(), self.width())), 2):
            first = int((start + (x - box.left()) / scale - self.low) / PEAK_STEP)
            last = max(int((start + (x + 2 - box.left()) / scale - self.low) / PEAK_STEP), first + 1)
            part = self.peaks[max(first, 0):max(last, 0)]
            if len(part):
                half = float(part.max()) * (self.wave_height / 2 - 3)
                painter.drawLine(QPointF(x, middle - half), QPointF(x, middle + half))
