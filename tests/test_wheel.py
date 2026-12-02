import importlib.util
import os
import unittest

HAS_QT = importlib.util.find_spec("PySide6") is not None


@unittest.skipUnless(HAS_QT, "PySide6 не установлен")
class WheelGuardTest(unittest.TestCase):
    def test_wheel_scrolls_page_instead_of_changing_values(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtCore import QPoint, QPointF, Qt
        from PySide6.QtGui import QWheelEvent
        from PySide6.QtWidgets import (
            QApplication, QComboBox, QDoubleSpinBox, QScrollArea, QSpinBox, QVBoxLayout, QWidget,
        )

        from streamix.ui.wheel_guard import WheelGuard

        app = QApplication.instance() or QApplication([])
        guard = WheelGuard()
        app.installEventFilter(guard)
        self.addCleanup(app.removeEventFilter, guard)

        page = QWidget()
        layout = QVBoxLayout(page)
        combo = QComboBox()
        combo.addItems(["a", "b", "c"])
        combo.setCurrentIndex(1)
        spin, seconds = QSpinBox(), QDoubleSpinBox()
        fields = (combo, spin, seconds)
        for field in fields:
            layout.addWidget(field)
        spin.setValue(10)
        seconds.setValue(10)
        page.setMinimumHeight(2000)
        area = QScrollArea()
        area.setWidget(page)
        area.resize(300, 200)
        area.show()
        app.processEvents()

        def wheel(widget):
            position = QPointF(5, 5)
            event = QWheelEvent(
                position, widget.mapToGlobal(position), QPoint(0, 0), QPoint(0, -120),
                Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
                Qt.ScrollPhase.NoScrollPhase, False,
            )
            QApplication.sendEvent(widget, event)

        for field in fields:
            field.setFocus()  # даже выбранное поле не меняется
            before = area.verticalScrollBar().value()
            wheel(field)
            self.assertGreater(area.verticalScrollBar().value(), before, type(field).__name__)
        self.assertEqual((combo.currentIndex(), spin.value(), seconds.value()), (1, 10, 10.0))
        area.close()
