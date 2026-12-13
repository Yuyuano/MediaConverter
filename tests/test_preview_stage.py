"""预览舞台（gui/widgets/preview_stage.py）测试（offscreen）。

覆盖「按显示比例摆放视频层」的核心契约：16:9 / 竖屏 / 超宽比的几何、
居中、未知比例隐藏、尺寸变化信号。这是预览卡不再出现黑边的几何基础。
"""
import os
import unittest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PyQt6.QtWidgets import QApplication, QWidget  # noqa: E402

from gui.widgets.preview_stage import PreviewStage  # noqa: E402


class _Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.video = QWidget()
        self.stage = PreviewStage(self.video)
        self.addCleanup(self.stage.deleteLater)
        self.stage.show()

    def _show(self, width: int, height: int):
        self.stage.resize(width, height)
        QApplication.processEvents()

    def _assert_ratio(self, expected: float, tolerance: float = 0.02):
        geometry = self.video.geometry()
        self.assertGreater(geometry.width(), 0)
        self.assertGreater(geometry.height(), 0)
        ratio = geometry.width() / geometry.height()
        self.assertAlmostEqual(ratio, expected, delta=tolerance,
                               msg=f'视频层比例 {ratio:.3f} != {expected:.3f}')


class TestPreviewStageGeometry(_Base):

    def test_starts_hidden_without_video(self):
        self._show(400, 300)
        self.assertFalse(self.video.isVisible())
        self.assertEqual(self.stage.frame_aspect(), 0.0)

    def test_landscape_ratio_is_letterbox_free(self):
        self._show(640, 360)
        self.stage.set_frame_aspect(16 / 9)
        self.assertTrue(self.video.isVisible())
        self._assert_ratio(16 / 9)
        # 16:9 塞进 16:9 舞台应铺满
        self.assertEqual(self.video.geometry().width(), 640)
        self.assertEqual(self.video.geometry().height(), 360)

    def test_portrait_ratio_is_pillarbox_free(self):
        self._show(640, 480)
        self.stage.set_frame_aspect(9 / 16)
        self._assert_ratio(9 / 16)
        # 竖屏：高度占满，宽度居中
        self.assertEqual(self.video.geometry().height(), 480)
        self.assertGreater(self.video.geometry().left(), 0)

    def test_centered_in_stage(self):
        self._show(800, 400)
        self.stage.set_frame_aspect(4 / 3)
        geometry = self.video.geometry()
        self.assertAlmostEqual(geometry.center().x(), 400, delta=1)
        self.assertAlmostEqual(geometry.center().y(), 200, delta=1)

    def test_clear_hides_video(self):
        self._show(640, 360)
        self.stage.set_frame_aspect(16 / 9)
        self.assertTrue(self.video.isVisible())
        self.stage.clear()
        QApplication.processEvents()
        self.assertFalse(self.video.isVisible())
        self.assertEqual(self.stage.frame_aspect(), 0.0)

    def test_invalid_aspect_is_ignored(self):
        self._show(640, 360)
        self.stage.set_frame_aspect(16 / 9)
        self.stage.set_frame_aspect(-1)
        self.assertEqual(self.stage.frame_aspect(), 0.0)
        self.stage.set_frame_aspect(0)
        self.assertEqual(self.stage.frame_aspect(), 0.0)

    def test_video_resized_signal_on_geometry_change(self):
        seen = []
        self.stage.video_resized.connect(lambda: seen.append(True))
        self._show(640, 360)
        self.stage.set_frame_aspect(16 / 9)
        self.assertGreaterEqual(len(seen), 1)
        # 同样的比例 / 尺寸不重复发信号
        count = len(seen)
        self.stage.set_frame_aspect(16 / 9)
        self.assertEqual(len(seen), count)

    def test_object_names_for_qss(self):
        self.assertEqual(self.stage.objectName(), 'previewStage')
        self.assertEqual(self.video.parent(), self.stage)
        self.assertGreaterEqual(self.stage.minimumHeight(), 240)
