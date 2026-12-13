"""时间轴控件（gui/widgets/timeline.py）测试（offscreen）。"""
import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from unittest.mock import patch  # noqa: E402

from PyQt6.QtCore import QPoint, QPointF, QRectF  # noqa: E402
from PyQt6.QtGui import QContextMenuEvent, QPalette  # noqa: E402
from PyQt6.QtWidgets import QApplication, QGraphicsView, QMenu  # noqa: E402

from core.sprites import SpriteIndex  # noqa: E402
from gui import design as D  # noqa: E402
from gui.widgets.timeline import TimelineView  # noqa: E402


class _Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix='mediaconverter-timeline-')
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)
        self.view = TimelineView()
        self.addCleanup(self._destroy)
        self.view.resize(900, 160)
        self.view.set_duration(30.0)

    def _destroy(self):
        try:
            self.view.deleteLater()
        except RuntimeError:
            pass


class TestTimelineModel(_Base):

    def test_initial_state(self):
        self.assertEqual(self.view.duration, 30.0)
        self.assertEqual(self.view.selection, (0.0, 30.0))
        self.assertEqual(self.view.playhead, 0.0)

    def test_set_range_clamps_and_orders(self):
        self.view.set_range(-5, 99)
        self.assertEqual(self.view.selection, (0.0, 30.0))
        self.view.set_range(20, 10)
        self.assertEqual(self.view.selection, (10.0, 20.0))

    def test_set_playhead_clamps(self):
        self.view.set_playhead(-1)
        self.assertEqual(self.view.playhead, 0.0)
        self.view.set_playhead(999)
        self.assertEqual(self.view.playhead, 30.0)

    def test_time_x_roundtrip(self):
        for seconds in (0.0, 5.0, 17.25, 30.0):
            x = self.view.time_to_x(seconds)
            self.assertAlmostEqual(self.view.x_to_time(x), seconds, places=6)

    def test_zoom_clamped(self):
        self.view.set_px_per_sec(0)
        self.assertGreaterEqual(self.view.px_per_sec, D.TIMELINE_MIN_PX_PER_SEC)
        self.view.set_px_per_sec(10 ** 9)
        self.assertLessEqual(self.view.px_per_sec, D.TIMELINE_MAX_PX_PER_SEC)

    def test_zoom_anchor_keeps_time_position(self):
        self.view.set_px_per_sec(40.0, anchor_time=10.0, anchor_viewport_x=200)
        anchor_x = self.view.time_to_x(10.0)
        self.view.zoom_in()
        self.assertGreater(self.view.px_per_sec, 40.0)
        self.assertGreater(self.view.time_to_x(10.0), anchor_x)

    def test_snap_to_keyframe(self):
        self.view.set_px_per_sec(100.0)
        self.view.set_keyframes([0.0, 2.0, 4.0, 6.0])
        self.assertAlmostEqual(self.view.snap_time(2.03), 2.0)
        self.assertAlmostEqual(self.view.snap_time(3.0), 3.0)   # 超出吸附阈值
        self.assertAlmostEqual(self.view.snap_time(2.03, tolerance_px=0.0), 2.03)

    def test_next_keyframe(self):
        self.view.set_keyframes([0.0, 2.0, 4.0])
        self.assertEqual(self.view.next_keyframe(1.0, 1), 2.0)
        self.assertEqual(self.view.next_keyframe(3.0, 1), 4.0)
        self.assertIsNone(self.view.next_keyframe(4.0, 1))
        self.assertEqual(self.view.next_keyframe(3.0, -1), 2.0)
        self.assertIsNone(self.view.next_keyframe(0.0, -1))

    def test_drag_start_handle_emits_range(self):
        captured = []
        self.view.range_changed.connect(
            lambda start, end: captured.append((start, end)))
        self.view._drag_mode = 'start'
        self.view._apply_drag(self.view.time_to_x(5.0))
        self.view._drag_mode = ''
        self.assertTrue(captured)
        self.assertAlmostEqual(captured[-1][0], 5.0, places=6)
        self.assertEqual(captured[-1][1], 30.0)

    def test_drag_end_handle_clamped(self):
        captured = []
        self.view.range_changed.connect(
            lambda start, end: captured.append((start, end)))
        self.view._drag_mode = 'end'
        self.view._apply_drag(self.view.time_to_x(999.0))
        self.view._drag_mode = ''
        self.assertTrue(captured)
        self.assertAlmostEqual(captured[-1][1], 30.0, places=6)

    def test_drag_playhead_emits_seek(self):
        captured = []
        self.view.seek_requested.connect(captured.append)
        self.view._drag_mode = 'playhead'
        self.view._apply_drag(self.view.time_to_x(12.0))
        self.view._drag_mode = ''
        self.assertTrue(captured)
        self.assertAlmostEqual(captured[-1], 12.0, places=6)

    def test_shift_snap_when_dragging(self):
        self.view.set_px_per_sec(100.0)
        self.view.set_keyframes([0.0, 5.0, 10.0])
        captured = []
        self.view.seek_requested.connect(captured.append)
        self.view._drag_mode = 'playhead'
        self.view._apply_drag(self.view.time_to_x(5.04), snap=True)
        self.view._drag_mode = ''
        self.assertAlmostEqual(captured[-1], 5.0, places=6)


class TestTimelineFilmstrip(_Base):
    """缩略图胶片条：等比分格、按缩放抽帧、帧间无缝"""

    def _sprite_index(self, thumb_w=160, thumb_h=90, interval=5.0,
                      duration=694.0, grid=(5, 5)):
        from PyQt6.QtGui import QColor, QPixmap
        path = str(self.dir / f'sheet_{thumb_w}x{thumb_h}.jpg')
        pixmap = QPixmap(800, 450)
        pixmap.fill(QColor('#336699'))
        self.assertTrue(pixmap.save(path, 'JPG'))
        return SpriteIndex(files=(path,), duration=duration,
                           interval=interval, grid=grid, thumb_w=thumb_w,
                           thumb_h=thumb_h, source='in.mp4', root=str(self.dir))

    def test_frame_width_keeps_source_aspect(self):
        self.view.set_sprites(self._sprite_index(160, 90))
        self.assertEqual(self.view.frame_width(),
                         round(D.TIMELINE_TRACK_H * 160 / 90))

    def test_frame_width_portrait_and_min_clamp(self):
        self.view.set_sprites(self._sprite_index(90, 160))
        self.assertGreaterEqual(self.view.frame_width(),
                                D.TIMELINE_MIN_FRAME_W)
        self.assertEqual(self.view.frame_width(),
                         round(D.TIMELINE_TRACK_H * 90 / 160))
        # 极端宽高比仍不能退化回「几像素细条」
        self.view.set_sprites(self._sprite_index(1000, 100))
        self.assertGreaterEqual(self.view.frame_width(),
                                D.TIMELINE_MIN_FRAME_W)

    def _filmstrip(self):
        self.view.set_duration(694.0)
        self.view.set_sprites(self._sprite_index())
        self.view.set_px_per_sec(1.5)

    def test_filmstrip_slots_are_contiguous(self):
        self._filmstrip()
        slots = self.view._filmstrip_slots(QRectF(0.0, 0.0, 1000.0, 120.0))
        self.assertGreater(len(slots), 2)
        for (_, x, width), (_, next_x, next_width) in zip(slots, slots[1:]):
            # 相邻帧首尾相接（右边缘允许 1px 重叠覆盖栅格缝），不能露出背景
            self.assertGreaterEqual(x + width, next_x)
            self.assertLessEqual(x + width, next_x + 1)
        # 总宽度覆盖可见轨道，且最后一帧不越过视频结尾
        content_end = self.view.time_to_x(self.view.duration)
        self.assertGreaterEqual(slots[-1][1] + slots[-1][2] - 1,
                                min(1000.0, content_end) - self.view.frame_width())
        self.assertLessEqual(slots[-1][1] + slots[-1][2], content_end + 0.5)

    def test_slots_decimate_when_zoomed_out(self):
        """缩小时按缩放抽帧：格数只与视口宽度有关，不随雪碧图格数暴涨"""
        self._filmstrip()
        slots = self.view._filmstrip_slots(QRectF(0.0, 0.0, 900.0, 120.0))
        self.assertLessEqual(len(slots), int(900 / self.view.frame_width()) + 2)

    def test_paint_with_sprites_fills_track(self):
        self._filmstrip()
        image = self.view.grab().toImage()
        self.assertFalse(image.isNull())
        # 轨道区域在左右两端都应被缩略图覆盖（不是只有零星几格）
        track_y = D.TIMELINE_RULER_H + D.TIMELINE_TRACK_H // 2
        self.assertGreater(image.width(), 0)
        self.assertGreater(track_y, 0)
        # 左端第一格必须画到：取第一格中心，颜色不应等于轨道底色
        track = self.view._token('control', QPalette.ColorRole.Base)
        center_x = int(D.TIMELINE_MARGIN + self.view.frame_width() / 2)
        self.assertNotEqual(image.pixelColor(center_x, track_y), track)


class TestTimelineSequence(_Base):
    """多段序列：总时长 / 选段 / 拖入插入位置 / 段内裁剪"""

    def _clips(self):
        from gui.widgets.timeline import TimelineClip
        return [
            TimelineClip(source='a.mp4', name='a.mp4',
                         start=0.0, end=10.0, duration=10.0),
            TimelineClip(source='b.mp4', name='b.mp4',
                         start=2.0, end=8.0, duration=8.0),
        ]

    def test_duration_and_selection_follow_sequence(self):
        self.view.set_sequence(self._clips(), selected=1)
        self.assertAlmostEqual(self.view.duration, 16.0)
        self.assertEqual(self.view.selected_index, 1)
        start, end = self.view.selection
        self.assertAlmostEqual(start, 12.0)
        self.assertAlmostEqual(end, 18.0)
        # 跨段播放头定位：第二段起点之后
        self.view.set_playhead(13.0)
        self.assertAlmostEqual(self.view.playhead, 13.0)

    def test_insert_index_uses_clip_midpoints(self):
        self.view.set_sequence(self._clips(), selected=0)
        self.view.set_px_per_sec(20.0)
        self.assertEqual(self.view._insert_index(self.view.time_to_x(3.0)), 0)
        self.assertEqual(self.view._insert_index(self.view.time_to_x(12.0)), 1)
        self.assertEqual(
            self.view._insert_index(self.view.time_to_x(15.9)), 2)
        # 空轨道永远插到 0
        self.view.clear_sequence()
        self.assertEqual(self.view._insert_index(100.0), 0)

    def test_clip_at_returns_hit_clip(self):
        self.view.set_sequence(self._clips(), selected=0)
        self.view.set_px_per_sec(20.0)
        self.assertEqual(self.view._clip_at(self.view.time_to_x(1.0)), 0)
        self.assertEqual(self.view._clip_at(self.view.time_to_x(11.0)), 1)
        # 第一段后半段仍属于第一段（不能按段中点/边界归后一段误判）
        self.assertEqual(self.view._clip_at(self.view.time_to_x(5.5)), 0)
        self.assertEqual(self.view._clip_at(self.view.time_to_x(9.99)), 0)
        self.assertEqual(self.view._clip_at(self.view.time_to_x(10.0)), 1)
        # 超出序列：左侧第一段、右侧最后一段
        self.assertEqual(self.view._clip_at(self.view.time_to_x(-3.0)), 0)
        self.assertEqual(self.view._clip_at(self.view.time_to_x(999.0)), 1)

    def test_context_menu_deletes_clip(self):
        self.view.set_sequence(self._clips(), selected=0)
        captured = []
        self.view.clip_delete_requested.connect(captured.append)
        menu = self.view.build_clip_menu(1)
        action = next(item for item in menu.actions()
                      if item.text() == '删除片段')
        action.trigger()
        self.assertEqual(captured, [1])

    def test_context_menu_selects_clip_under_cursor(self):
        self.view.set_sequence(self._clips(), selected=0)
        self.view.set_px_per_sec(20.0)
        self.view.resize(800, 140)
        self.view.show()
        QApplication.processEvents()
        captured = []
        self.view.clip_selected.connect(captured.append)
        point = self.view.mapFromScene(
            QPointF(self.view.time_to_x(13.0), 60.0))
        event = QContextMenuEvent(
            QContextMenuEvent.Reason.Mouse, point,
            self.view.mapToGlobal(point))
        with patch.object(QMenu, 'exec', return_value=None) as exec_menu:
            self.view.contextMenuEvent(event)
        self.assertTrue(exec_menu.called)
        self.assertEqual(captured, [1])
        self.assertEqual(self.view.selected_index, 1)

    def test_context_menu_ignored_on_empty_timeline(self):
        self.view.clear_sequence()
        point = QPoint(200, 60)
        event = QContextMenuEvent(QContextMenuEvent.Reason.Mouse, point,
                                  self.view.mapToGlobal(point))
        with patch.object(QMenu, 'exec', return_value=None) as exec_menu:
            self.view.contextMenuEvent(event)
        self.assertFalse(exec_menu.called)

    def test_trim_handle_emits_clip_trim_changed(self):
        self.view.set_sequence(self._clips(), selected=0)
        self.view.set_px_per_sec(20.0)
        captured = []
        self.view.clip_trim_changed.connect(
            lambda index, start, end: captured.append((index, start, end)))
        self.view._drag_mode = 'end'
        self.view._apply_drag(self.view.time_to_x(5.0))
        self.view._drag_mode = ''
        self.assertTrue(captured)
        index, start, end = captured[-1]
        self.assertEqual(index, 0)
        self.assertAlmostEqual(start, 0.0)
        self.assertAlmostEqual(end, 5.0)
        self.assertAlmostEqual(self.view.clips[0].end, 5.0)

    def test_paint_sequence_with_clips_does_not_crash(self):
        from PyQt6.QtGui import QColor, QPixmap
        from gui.widgets.timeline import TimelineClip
        # 一段有雪碧图、一段没有（占位色块），两段都要能画
        path = str(self.dir / 'seq_sheet.jpg')
        pixmap = QPixmap(800, 450)
        pixmap.fill(QColor('#336699'))
        self.assertTrue(pixmap.save(path, 'JPG'))
        index = SpriteIndex(files=(path,), duration=30.0, interval=1.0,
                            grid=(5, 5), thumb_w=160, thumb_h=90,
                            source='a.mp4', root=str(self.dir))
        self.view.set_sequence([
            TimelineClip(source='a.mp4', name='a.mp4', start=0.0,
                         end=10.0, duration=10.0, sprites=index),
            TimelineClip(source='b.mp4', name='b.mp4', start=2.0,
                         end=8.0, duration=8.0),
        ], selected=1)
        self.view.resize(800, 140)
        self.view.show()
        QApplication.processEvents()
        image = self.view.grab().toImage()
        self.assertFalse(image.isNull())
        self.assertGreater(image.width(), 0)
        self.assertEqual(len(self.view.clips), 2)

    def test_clip_payload_parses_pool_mime(self):
        import json
        from PyQt6.QtCore import QMimeData
        from gui.widgets.media_pool import CLIP_MIME
        mime = QMimeData()
        payload = {'source': 'C:/videos/a.mp4', 'duration': 12.5}
        mime.setData(CLIP_MIME, json.dumps(payload).encode('utf-8'))
        self.assertEqual(self.view._clip_payload(mime), payload)
        empty = QMimeData()
        self.assertIsNone(self.view._clip_payload(empty))

    def test_clip_selected_signal_on_click(self):
        self.view.set_sequence(self._clips(), selected=0)
        self.view.resize(600, 120)
        self.view.show()
        QApplication.processEvents()
        captured = []
        self.view.clip_selected.connect(captured.append)
        self.view.set_px_per_sec(20.0)
        from PyQt6.QtCore import QPointF
        # 直接模拟选中第二段的点击（避开 QTest 事件构造）
        index = self.view._clip_at(self.view.time_to_x(13.0))
        self.view.set_selected_clip(index)
        self.view.clip_selected.emit(index)
        self.assertEqual(captured[-1], 1)


class TestTimelinePainting(_Base):

    def _sprite_index(self):
        # 用 Qt 自己生成一张合法 jpg，避免测试依赖真实 ffmpeg
        from PyQt6.QtGui import QColor, QPixmap
        path = str(self.dir / 'sheet.jpg')
        pixmap = QPixmap(800, 450)
        pixmap.fill(QColor('#336699'))
        self.assertTrue(pixmap.save(path, 'JPG'))
        return SpriteIndex(files=(path,), duration=30.0, interval=1.0,
                           grid=(5, 5), thumb_w=160, thumb_h=90,
                           source='in.mp4', root=str(self.dir))

    def test_paint_with_sprites_and_keyframes(self):
        self.view.set_sprites(self._sprite_index())
        self.view.set_keyframes([0.0, 5.0, 10.0])
        self.view.set_range(5.0, 20.0)
        self.view.set_playhead(10.0)
        image = self.view.grab().toImage()
        self.assertFalse(image.isNull())
        self.assertGreater(image.width(), 0)

    def test_paint_without_sprites_shows_placeholder(self):
        image = self.view.grab().toImage()
        self.assertFalse(image.isNull())

    def test_paint_zero_duration_does_not_crash(self):
        self.view.set_duration(0.0)
        self.view.grab()
        self.assertEqual(self.view.time_to_x(5.0), D.TIMELINE_MARGIN)

    def test_is_qgraphics_view(self):
        self.assertIsInstance(self.view, QGraphicsView)


if __name__ == '__main__':
    unittest.main()
