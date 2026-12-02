"""Лёгкие анимации: отклик кнопки, смена вкладки, указатель в меню.

Рисуются отдельными слоями поверх виджетов и сразу удаляются, чтобы не замедлять интерфейс.
"""

from PySide6.QtCore import (
    QEasingCurve, QEvent, QObject, QPropertyAnimation, QRect, Qt, QVariantAnimation,
)
from PySide6.QtGui import QColor, QPainter, QPixmap
from PySide6.QtWidgets import QApplication, QListWidget, QPushButton, QStackedWidget, QWidget

PRESS_MS, PAGE_MS, NAV_MS = 280, 180, 200

_enabled = True


def set_enabled(value: bool) -> None:
    """Производительный режим выключает все анимации."""
    global _enabled
    _enabled = value
    application = QApplication.instance()
    if application:
        for effect in (Qt.UIEffect.UI_AnimateCombo, Qt.UIEffect.UI_AnimateMenu,
                       Qt.UIEffect.UI_AnimateTooltip, Qt.UIEffect.UI_FadeTooltip):
            application.setEffectEnabled(effect, value)


def enabled() -> bool:
    return _enabled


class _Layer(QWidget):
    """Временный слой, не мешающий мыши; progress идёт от 0 до 1."""

    def __init__(self, parent: QWidget, duration: int):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.progress = 0.0
        self._animation = QVariantAnimation(self)
        self._animation.setStartValue(0.0)
        self._animation.setEndValue(1.0)
        self._animation.setDuration(duration)
        self._animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._animation.valueChanged.connect(self._step)
        self._animation.finished.connect(self.deleteLater)

    def run(self) -> None:
        self.show()
        self.raise_()
        self._animation.start()

    def _step(self, value) -> None:
        self.progress = float(value)
        self.update()


class Ripple(_Layer):
    def __init__(self, button: QPushButton, center):
        super().__init__(button, PRESS_MS)
        self.center = center
        self.setGeometry(button.rect())

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        color = QColor(self.palette().buttonText().color())
        color.setAlpha(int(70 * (1 - self.progress)))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(color)
        radius = (self.width() + self.height()) * self.progress
        painter.drawEllipse(self.center, radius, radius)


class PressFeedback(QObject):
    """Фильтр событий приложения: волна от точки нажатия на любой кнопке."""

    def eventFilter(self, watched, event):
        if (_enabled and event.type() == QEvent.Type.MouseButtonPress
                and isinstance(watched, QPushButton)
                and watched.isEnabled() and event.button() == Qt.MouseButton.LeftButton):
            Ripple(watched, event.position()).run()
        return False


class PageFade(_Layer):
    """Снимок прежней страницы растворяется поверх новой."""

    def __init__(self, stack: QWidget, picture: QPixmap):
        super().__init__(stack, PAGE_MS)
        self.picture = picture
        self.setGeometry(stack.rect())

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setOpacity(1 - self.progress)
        painter.drawPixmap(0, int(10 * self.progress), self.picture)


def switch_page(stack: QStackedWidget, index: int) -> None:
    current = stack.currentWidget()
    if (not _enabled or current is None or stack.currentIndex() == index
            or not stack.isVisible()):
        stack.setCurrentIndex(index)
        return
    picture = current.grab()
    stack.setCurrentIndex(index)
    PageFade(stack, picture).run()


class NavIndicator(QWidget):
    """Полоска у выбранного пункта меню, плавно переезжающая к новому."""

    def __init__(self, navigation: QListWidget):
        super().__init__(navigation.viewport())
        self.navigation = navigation
        self.setObjectName("navIndicator")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self._animation = QPropertyAnimation(self, b"geometry", self)
        self._animation.setDuration(NAV_MS)
        self._animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        navigation.currentRowChanged.connect(lambda _: self.move_to_current())
        navigation.installEventFilter(self)

    def target(self) -> QRect:
        item = self.navigation.currentItem()
        # До показа окна стили не применены: расчёт сейчас закрепил бы неверную раскладку.
        if item is None or not self.navigation.isVisible():
            return QRect()
        row = self.navigation.visualItemRect(item)
        return QRect(row.x(), row.y() + 7, 4, row.height() - 14)

    def move_to_current(self, animated: bool = True) -> None:
        target = self.target()
        self._animation.stop()
        if _enabled and animated and self.isVisible() and not self.geometry().isNull():
            self._animation.setStartValue(self.geometry())
            self._animation.setEndValue(target)
            self._animation.start()
        else:
            self.setGeometry(target)
        self.raise_()

    def eventFilter(self, watched, event):
        # Смена темы и шрифта меняет высоту пунктов меню.
        if event.type() in (QEvent.Type.Resize, QEvent.Type.Show, QEvent.Type.StyleChange,
                            QEvent.Type.FontChange):
            self.move_to_current(animated=False)
        return False
