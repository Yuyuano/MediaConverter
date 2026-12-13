"""框选裁剪覆盖层（gui/widgets/crop_overlay.py）测试（offscreen）。"""
import os
import unittest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PyQt6.QtCore import QEvent, QPointF, Qt  # noqa: E402
from PyQt6.QtGui import QColor, QKeyEvent, QMouseEvent, QPixmap  # noqa: E402
from PyQt6.QtWidgets import QApplication  # noqa: E402

from gui.widgets.crop_overlay import CropOverlay  # noqa: E402


class _Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.overlay = CropOverlay()
        self.overlay.resize(640, 480)
        self.overlay.show()
        QApplication.processEvents()
        self.addCleanup(self.overlay.deleteLater)
        pixmap = QPixmap(320, 180)
        pixmap.fill(QColor('#336699'))
        self.overlay.set_frame(pixmap, None)
        QApplication.processEvents()

    def _point(self, ix, iy):
        return self.overlay.canvas._i2w(ix, iy)

    def _event(self, kind, point, buttons=Qt.MouseButton.LeftButton):
        button = (Qt.MouseButton.NoButton
                  if kind == QEvent.Type.MouseMove
                  else Qt.MouseButton.LeftButton)
        return QMouseEvent(kind, QPointF(point), QPointF(point),
                           button, buttons, Qt.KeyboardModifier.NoModifier)

    def _drag(self, a, b):
        canvas = self.overlay.canvas
        canvas.mousePressEvent(self._event(
            QEvent.Type.MouseButtonPress, self._point(*a)))
        canvas.mouseMoveEvent(self._event(
            QEvent.Type.MouseMove, self._point(*b)))
        canvas.mouseReleaseEvent(self._event(
            QEvent.Type.MouseButtonRelease, self._point(*b),
            Qt.MouseButton.NoButton))


class TestCropOverlayGeometry(_Base):

    def test_new_box_drag(self):
        self._drag((10, 10), (110, 60))
        self.assertEqual(self.overlay.crop(), (10, 10, 100, 50))

    def test_move_keeps_size(self):
        self.overlay.set_crop((10, 10, 100, 50))
        self._drag((60, 35), (80, 45))
        self.assertEqual(self.overlay.crop(), (30, 20, 100, 50))

    def test_resize_se_handle(self):
        self.overlay.set_crop((10, 10, 100, 50))
        self._drag((110, 60), (160, 90))
        self.assertEqual(self.overlay.crop(), (10, 10, 150, 80))

    def test_aspect_lock_resize(self):
        self.overlay.set_crop((10, 10, 100, 50))
        self.overlay.check_lock.setChecked(True)   # 锁定 2:1
        self._drag((110, 60), (160, 200))
        self.assertEqual(self.overlay.crop(), (10, 10, 150, 75))

    def test_clamp_to_image_bounds(self):
        self._drag((300, 160), (400, 300))
        x, y, w, h = self.overlay.crop()
        self.assertGreaterEqual(w, 2)
        self.assertGreaterEqual(h, 2)
        self.assertLessEqual(x + w, 320)
        self.assertLessEqual(y + h, 180)

    def test_set_crop_programmatic_no_signal(self):
        captured = []
        self.overlay.crop_changed.connect(lambda *v: captured.append(v))
        self.overlay.set_crop((5, 5, 50, 50))
        self.assertEqual(captured, [])
        self.assertEqual(self.overlay.crop(), (5, 5, 50, 50))
        self.assertIn('W 50', self.overlay.label_value.text())

    def test_drag_emits_live_values(self):
        captured = []
        self.overlay.crop_changed.connect(lambda *v: captured.append(v))
        self._drag((10, 10), (110, 60))
        self.assertTrue(captured)
        self.assertEqual(captured[-1], (10, 10, 100, 50))
        self.assertIn('W 100', self.overlay.label_value.text())


class TestCropOverlayKeys(_Base):

    def test_enter_applies_escape_cancels(self):
        applied, cancelled = [], []
        self.overlay.applied.connect(lambda: applied.append(1))
        self.overlay.cancelled.connect(lambda: cancelled.append(1))
        canvas = self.overlay.canvas
        canvas.keyPressEvent(QKeyEvent(
            QEvent.Type.KeyPress, Qt.Key.Key_Return,
            Qt.KeyboardModifier.NoModifier))
        canvas.keyPressEvent(QKeyEvent(
            QEvent.Type.KeyPress, Qt.Key.Key_Escape,
            Qt.KeyboardModifier.NoModifier))
        self.assertEqual(applied, [1])
        self.assertEqual(cancelled, [1])

    def test_buttons_emit_signals(self):
        applied, cancelled = [], []
        self.overlay.applied.connect(lambda: applied.append(1))
        self.overlay.cancelled.connect(lambda: cancelled.append(1))
        self.overlay.btn_apply.click()
        self.overlay.btn_cancel.click()
        self.assertEqual(applied, [1])
        self.assertEqual(cancelled, [1])


if __name__ == '__main__':
    unittest.main()
