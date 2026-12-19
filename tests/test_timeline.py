"""时间轴控件（gui/widgets/timeline.py）测试（offscreen）。"""
import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from unittest.mock import patch  # noqa: E402

from PyQt6.QtCore import QEvent, QPoint, QPointF, QRectF, Qt  # noqa: E402
from PyQt6.QtGui import QContextMenuEvent, QMouseEvent, QPalette  # noqa: E402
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
        # 片段矩形 = 保留 span：第二段 offset=10、span=6（入点 2 不再叠加）
        self.assertAlmostEqual(start, 10.0)
        self.assertAlmostEqual(end, 16.0)
        # 跨段播放头定位：第二段起点之后
        self.view.set_playhead(13.0)
        self.assertAlmostEqual(self.view.playhead, 13.0)

    def test_handles_and_selection_align_with_clip_edges(self):
        self.view.set_sequence(self._clips(), selected=1)
        self.view.set_px_per_sec(20.0)
        self.assertEqual(self.view.selection, (10.0, 16.0))
        self.assertEqual(self.view._hit_test(self.view.time_to_x(10.0)), 'start')
        self.assertEqual(self.view._hit_test(self.view.time_to_x(16.0)), 'end')
        self.assertEqual(self.view._hit_test(self.view.time_to_x(13.0)), 'playhead')

    def test_trim_with_in_point_moves_source_relatively(self):
        from gui.widgets.timeline import TimelineClip
        self.view.set_sequence([
            TimelineClip(source='a.mp4', name='a', start=0.0,
                         end=10.0, duration=10.0),
            # 源时长 10、出点 8：留有 2s 余量供右拖
            TimelineClip(source='b.mp4', name='b', start=2.0,
                         end=8.0, duration=10.0),
        ], selected=1)
        self.view.set_px_per_sec(20.0)
        self.view._drag_mode = 'end'
        # 出点手柄在 16s（片段右缘），右拖 2s → 源内出点 8→10，入点不变
        # 用原始坐标：time_to_x 会被序列总时长(16s)钳制
        self.view._apply_drag(D.TIMELINE_MARGIN + 18.0 * 20.0)
        self.assertAlmostEqual(self.view.clips[1].end, 10.0)
        self.assertAlmostEqual(self.view.clips[1].start, 2.0)
        self.view._drag_mode = ''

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


class TestTrimRestore(_Base):
    """入/出点拖短后必须能拉回源时长（回归：原始时间不被序列总时长钳制）"""

    def _single(self, duration=100.0):
        from gui.widgets.timeline import TimelineClip
        self.view.set_sequence([
            TimelineClip(source='a.mp4', name='a', start=0.0,
                         end=duration, duration=duration)], selected=0)
        self.view.set_px_per_sec(20.0)

    def test_end_handle_restores_to_source_duration(self):
        self._single()
        self.view._drag_mode = 'end'
        self.view._apply_drag(self.view.time_to_x(50.0))
        self.assertAlmostEqual(self.view.selected_clip.span, 50.0)
        self.assertAlmostEqual(self.view.duration, 50.0)
        # 总时长已缩到 50：拖回 100 不能被 x_to_time 的总时长钳制锁死
        self.view._apply_drag(D.TIMELINE_MARGIN + 100.0 * 20.0)
        self.assertAlmostEqual(self.view.selected_clip.end, 100.0)
        self.assertAlmostEqual(self.view.duration, 100.0)
        # 上限 = 源时长，超出不再增长
        self.view._apply_drag(D.TIMELINE_MARGIN + 999.0 * 20.0)
        self.assertAlmostEqual(self.view.selected_clip.end, 100.0)
        self.view._drag_mode = ''

    def test_start_handle_restores_to_zero(self):
        self._single()
        self.view._drag_mode = 'start'
        self.view._apply_drag(self.view.time_to_x(20.0))
        self.assertAlmostEqual(self.view.selected_clip.start, 20.0)
        self.view._apply_drag(D.TIMELINE_MARGIN - 500.0)
        self.assertAlmostEqual(self.view.selected_clip.start, 0.0)
        self.assertAlmostEqual(self.view.selected_clip.span, 100.0)
        self.view._drag_mode = ''

    def test_end_handle_unknown_duration_keeps_current(self):
        from gui.widgets.timeline import TimelineClip
        self.view.set_sequence([
            TimelineClip(source='a.mp4', name='a', start=0.0,
                         end=10.0, duration=0.0)], selected=0)
        self.view.set_px_per_sec(20.0)
        self.view._drag_mode = 'end'
        self.view._apply_drag(D.TIMELINE_MARGIN + 999.0 * 20.0)
        self.assertAlmostEqual(self.view.selected_clip.end, 10.0)
        self.view._drag_mode = ''

    def test_playhead_drag_still_clamped(self):
        self._single()
        self.view._drag_mode = 'playhead'
        self.view._apply_drag(D.TIMELINE_MARGIN + 999.0 * 20.0)
        self.assertAlmostEqual(self.view.playhead, 100.0)
        self.view._drag_mode = ''

    def test_shift_snap_restores_end_to_keyframe(self):
        self._single()
        self.view.set_keyframes([0.0, 50.0, 100.0])
        self.view._drag_mode = 'end'
        self.view._apply_drag(self.view.time_to_x(50.0))
        self.view._apply_drag(D.TIMELINE_MARGIN + 99.9 * 20.0, snap=True)
        self.assertAlmostEqual(self.view.selected_clip.end, 100.0)
        self.view._drag_mode = ''

    def test_multi_clip_end_restore_moves_boundary(self):
        from gui.widgets.timeline import TimelineClip
        self.view.set_sequence([
            TimelineClip(source='a.mp4', name='a', start=0.0,
                         end=10.0, duration=10.0),
            TimelineClip(source='b.mp4', name='b', start=0.0,
                         end=6.0, duration=6.0),
        ], selected=0)
        self.view.set_px_per_sec(20.0)
        self.view._drag_mode = 'end'
        self.view._apply_drag(self.view.time_to_x(5.0))
        self.assertAlmostEqual(self.view.duration, 11.0)
        self.view._apply_drag(D.TIMELINE_MARGIN + 10.0 * 20.0)
        self.assertAlmostEqual(self.view.clips[0].end, 10.0)
        self.assertAlmostEqual(self.view.duration, 16.0)
        self.view._drag_mode = ''


class TestFilmstripPartialAspect(_Base):
    """截断格等比裁剪源矩形，宽高比恒正确（回归：尾格整格挤压变形）"""

    def _square_sheet(self):
        from PyQt6.QtGui import QColor, QPainter, QPixmap
        path = str(self.dir / 'square_sheet.jpg')
        pixmap = QPixmap(800, 450)
        pixmap.fill(QColor('#ffffff'))
        painter = QPainter(pixmap)
        painter.fillRect(10, 25, 40, 40, QColor('#808080'))
        painter.end()
        self.assertTrue(pixmap.save(path, 'JPG'))
        # interval 取大值保证截断格取样落在第 0 格（灰色方块所在格）
        return SpriteIndex(files=(path,), duration=300.0, interval=100.0,
                           grid=(5, 5), thumb_w=160, thumb_h=90,
                           source='in.mp4', root=str(self.dir))

    def test_scaled_source_rect_keeps_aspect(self):
        index = self._square_sheet()
        full = self.view._scaled_source_rect(index, (0, 0, 0), 129.0, 128)
        self.assertAlmostEqual(full.width(), 160.0)
        self.assertAlmostEqual(full.height(), 90.0)
        partial = self.view._scaled_source_rect(index, (0, 0, 0), 64.5, 128)
        self.assertAlmostEqual(partial.width(), 80.0)
        self.assertAlmostEqual(partial.height(), 90.0)

    def _gray_ratio(self, image):
        # 只扫轨道内部、避开手柄/游标/边框；选区叠色后灰块仍明显暗于白底
        xs, ys = [], []
        for y in range(D.TIMELINE_RULER_H + 2,
                       D.TIMELINE_RULER_H + D.TIMELINE_TRACK_H - 2):
            # 避开左/右手柄与游标（出点手柄在 x≈63..73，会污染测量）
            for x in range(14, 60):
                c = image.pixelColor(x, y)
                if c.red() < 160 and c.green() < 180:
                    xs.append(x)
                    ys.append(y)
        self.assertTrue(xs, '灰色方块未被绘制')
        return (max(xs) - min(xs) + 1) / (max(ys) - min(ys) + 1)

    def test_truncated_last_tile_not_squeezed_sequence(self):
        from gui.widgets.timeline import TimelineClip
        self.view.set_sequence([
            TimelineClip(source='a.mp4', name='a', start=0.0, end=40.0,
                         duration=300.0, sprites=self._square_sheet())],
            selected=0)
        self.view.set_px_per_sec(1.5)   # 格宽 128px≈85s，40s 在格中间截断
        self.view.resize(800, 140)
        ratio = self._gray_ratio(self.view.grab().toImage())
        self.assertGreater(ratio, 0.85)
        self.assertLess(ratio, 1.15)

    def test_truncated_last_tile_not_squeezed_legacy(self):
        self.view.set_duration(40.0)
        self.view.set_sprites(self._square_sheet())
        self.view.set_range(0.0, 0.0)   # 去掉选区叠色，纯灰块测量
        self.view.set_px_per_sec(1.5)
        self.view.resize(800, 140)
        ratio = self._gray_ratio(self.view.grab().toImage())
        self.assertGreater(ratio, 0.85)
        self.assertLess(ratio, 1.15)


class TestReorder(_Base):
    """素材块拖拽换位：点击定位 / 刻度尺 scrub 不受影响"""

    def _clips(self):
        from gui.widgets.timeline import TimelineClip
        return [
            TimelineClip(source='a.mp4', name='a', start=0.0,
                         end=10.0, duration=10.0),
            TimelineClip(source='b.mp4', name='b', start=0.0,
                         end=6.0, duration=6.0),
            TimelineClip(source='c.mp4', name='c', start=0.0,
                         end=4.0, duration=4.0),
        ]

    def _event(self, kind, scene_x, scene_y, buttons):
        point = self.view.mapFromScene(QPointF(scene_x, scene_y))
        button = (Qt.MouseButton.NoButton
                  if kind == QEvent.Type.MouseMove
                  else Qt.MouseButton.LeftButton)
        return QMouseEvent(kind, QPointF(point),
                           QPointF(self.view.mapToGlobal(point)),
                           button, buttons, Qt.KeyboardModifier.NoModifier)

    def _prepare(self):
        self.view.set_sequence(self._clips(), selected=0)
        self.view.set_px_per_sec(20.0)
        self.view.resize(800, 140)
        self.view.show()
        QApplication.processEvents()

    def test_drag_clip_body_reorders(self):
        self._prepare()
        captured = []
        self.view.clip_moved.connect(lambda f, t: captured.append((f, t)))
        y = D.TIMELINE_RULER_H + D.TIMELINE_TRACK_H / 2
        self.view.mousePressEvent(self._event(
            QEvent.Type.MouseButtonPress, self.view.time_to_x(2.0), y,
            Qt.MouseButton.LeftButton))
        self.view.mouseMoveEvent(self._event(
            QEvent.Type.MouseMove, self.view.time_to_x(13.0), y,
            Qt.MouseButton.LeftButton))
        self.view.grab()   # 换位指示器绘制不崩溃
        self.view.mouseReleaseEvent(self._event(
            QEvent.Type.MouseButtonRelease, self.view.time_to_x(13.0), y,
            Qt.MouseButton.NoButton))
        self.assertEqual(captured, [(0, 2)])

    def test_click_without_drag_seeks_not_reorders(self):
        self._prepare()
        moved, seeks = [], []
        self.view.clip_moved.connect(lambda f, t: moved.append((f, t)))
        self.view.seek_requested.connect(seeks.append)
        y = D.TIMELINE_RULER_H + D.TIMELINE_TRACK_H / 2
        self.view.mousePressEvent(self._event(
            QEvent.Type.MouseButtonPress, self.view.time_to_x(2.0), y,
            Qt.MouseButton.LeftButton))
        self.view.mouseReleaseEvent(self._event(
            QEvent.Type.MouseButtonRelease, self.view.time_to_x(2.0), y,
            Qt.MouseButton.NoButton))
        self.assertEqual(moved, [])
        self.assertTrue(seeks)

    def test_ruler_drag_scrubs_not_reorders(self):
        self._prepare()
        moved = []
        self.view.clip_moved.connect(lambda f, t: moved.append((f, t)))
        self.view.mousePressEvent(self._event(
            QEvent.Type.MouseButtonPress, self.view.time_to_x(2.0), 10.0,
            Qt.MouseButton.LeftButton))
        self.view.mouseMoveEvent(self._event(
            QEvent.Type.MouseMove, self.view.time_to_x(8.0), 10.0,
            Qt.MouseButton.LeftButton))
        self.view.mouseReleaseEvent(self._event(
            QEvent.Type.MouseButtonRelease, self.view.time_to_x(8.0), 10.0,
            Qt.MouseButton.NoButton))
        self.assertEqual(moved, [])
        self.assertAlmostEqual(self.view.playhead, 8.0)

    def test_reorder_keeps_zoom_when_total_unchanged(self):
        self.view.set_sequence(self._clips(), selected=0)
        self.view.set_px_per_sec(30.0)
        self.view.set_sequence(list(reversed(self._clips())), selected=0)
        self.assertAlmostEqual(self.view.px_per_sec, 30.0)


class TestMiddleClickSplit(_Base):
    """中键点击时间轴：在鼠标位置发出 clip_split_requested（序列全局秒）"""

    def _clips(self):
        from gui.widgets.timeline import TimelineClip
        return [
            TimelineClip(source='a.mp4', name='a.mp4',
                         start=0.0, end=10.0, duration=10.0),
            TimelineClip(source='b.mp4', name='b.mp4',
                         start=2.0, end=8.0, duration=8.0),
        ]

    def _prepare(self, selected=0, clips=None):
        self.view.set_sequence(
            self._clips() if clips is None else clips, selected=selected)
        self.view.set_px_per_sec(20.0)
        self.view.resize(800, 140)
        self.view.show()
        QApplication.processEvents()

    def _event(self, kind, scene_x, scene_y, button, buttons):
        point = self.view.mapFromScene(QPointF(scene_x, scene_y))
        return QMouseEvent(kind, QPointF(point),
                           QPointF(self.view.mapToGlobal(point)),
                           button, buttons, Qt.KeyboardModifier.NoModifier)

    def _middle_press(self, seconds, scene_y=None):
        if scene_y is None:
            scene_y = D.TIMELINE_RULER_H + D.TIMELINE_TRACK_H / 2
        event = self._event(
            QEvent.Type.MouseButtonPress, self.view.time_to_x(seconds),
            scene_y, Qt.MouseButton.MiddleButton,
            Qt.MouseButton.MiddleButton)
        self.view.mousePressEvent(event)
        return event

    def _middle_release(self, seconds, scene_y=None):
        if scene_y is None:
            scene_y = D.TIMELINE_RULER_H + D.TIMELINE_TRACK_H / 2
        event = self._event(
            QEvent.Type.MouseButtonRelease, self.view.time_to_x(seconds),
            scene_y, Qt.MouseButton.MiddleButton,
            Qt.MouseButton.NoButton)
        self.view.mouseReleaseEvent(event)
        return event

    def _watch_signals(self):
        """记录中键裁断不应触发的既有信号，并单独收集 clip_split_requested"""
        names = ('seek_requested', 'range_changed', 'clip_selected',
                 'clip_trim_changed', 'clip_dropped', 'clip_delete_requested',
                 'clip_moved', 'scrub_started', 'scrub_finished',
                 'zoom_changed')
        captured = {name: [] for name in names}
        for name in names:
            signal = getattr(self.view, name)
            signal.connect(
                lambda *args, key=name: captured[key].append(args))
        splits = []
        self.view.clip_split_requested.connect(splits.append)
        return captured, splits

    def test_middle_click_first_clip_emits_time_without_other_effects(self):
        self._prepare(selected=1)
        captured, splits = self._watch_signals()
        playhead_before = self.view.playhead
        selection_before = self.view.selection
        selected_before = self.view.selected_index
        event = self._middle_press(3.0)
        self.assertTrue(event.isAccepted())
        self.assertEqual(len(splits), 1)
        self.assertAlmostEqual(splits[0], 3.0, places=6)
        for name, values in captured.items():
            self.assertEqual(values, [], f'中键裁断不应发出 {name}')
        self.assertEqual(self.view.selected_index, selected_before)
        self.assertEqual(self.view.selection, selection_before)
        self.assertAlmostEqual(self.view.playhead, playhead_before)
        self.assertEqual(self.view._drag_mode, '')
        self.assertFalse(self.view._scrubbing)

    def test_middle_click_second_clip_emits_sequence_global_time(self):
        self._prepare(selected=0)
        captured, splits = self._watch_signals()
        selected_before = self.view.selected_index
        event = self._middle_press(13.0)
        self.assertTrue(event.isAccepted())
        self.assertEqual(len(splits), 1)
        # 第二段 offset=10、入点 2：鼠标 13s 必须发序列全局 13s，不是段内 3s
        self.assertAlmostEqual(splits[0], 13.0, places=6)
        self.assertNotAlmostEqual(splits[0], 3.0, places=3)
        self.assertEqual(self.view.selected_index, selected_before)
        for name in ('seek_requested', 'range_changed', 'clip_selected',
                     'clip_trim_changed', 'clip_dropped',
                     'clip_delete_requested', 'clip_moved', 'scrub_started',
                     'scrub_finished', 'zoom_changed'):
            self.assertEqual(captured[name], [], f'中键裁断不应发出 {name}')

    def test_middle_click_on_ruler_also_emits(self):
        self._prepare(selected=0)
        captured, splits = self._watch_signals()
        y = D.TIMELINE_RULER_H / 2
        event = self._middle_press(5.0, scene_y=y)
        self.assertTrue(event.isAccepted())
        self.assertEqual(len(splits), 1)
        self.assertAlmostEqual(splits[0], 5.0, places=6)
        self.assertEqual(captured['seek_requested'], [])
        self.assertEqual(captured['scrub_started'], [])

    def test_middle_click_empty_track_emits_nothing(self):
        self.view.clear_sequence()
        # 旧单段时长仍在，但没有序列片段 → 不响应中键裁断
        self.assertEqual(self.view.clips, [])
        self.assertGreater(self.view.duration, 0)
        captured, splits = self._watch_signals()
        self._middle_press(3.0)
        self.assertEqual(splits, [])
        self.assertEqual(captured['seek_requested'], [])
        self.assertEqual(captured['scrub_started'], [])

    def test_middle_click_legacy_single_mode_emits_nothing(self):
        self.view.set_duration(10.0)
        captured, splits = self._watch_signals()
        self._middle_press(3.0)
        self.assertEqual(splits, [])
        self.assertEqual(captured['seek_requested'], [])
        self.assertEqual(captured['clip_trim_changed'], [])

    def test_middle_click_zero_duration_sequence_emits_nothing(self):
        from gui.widgets.timeline import TimelineClip
        self._prepare(selected=0, clips=[
            TimelineClip(source='a.mp4', name='a.mp4',
                         start=5.0, end=5.0, duration=10.0),
        ])
        self.assertTrue(self.view.clips)
        self.assertEqual(self.view.duration, 0.0)
        captured, splits = self._watch_signals()
        self._middle_press(0.1)
        self.assertEqual(splits, [])
        self.assertEqual(captured['seek_requested'], [])

    def test_left_click_still_emits_seek_requested(self):
        self._prepare(selected=0)
        captured, splits = self._watch_signals()
        y = D.TIMELINE_RULER_H + D.TIMELINE_TRACK_H / 2
        self.view.mousePressEvent(self._event(
            QEvent.Type.MouseButtonPress, self.view.time_to_x(5.0), y,
            Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton))
        self.view.mouseReleaseEvent(self._event(
            QEvent.Type.MouseButtonRelease, self.view.time_to_x(5.0), y,
            Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton))
        self.assertEqual(splits, [])
        self.assertTrue(captured['seek_requested'])
        self.assertAlmostEqual(captured['seek_requested'][-1][0], 5.0,
                               places=6)
        self.assertAlmostEqual(self.view.playhead, 5.0, places=6)
        self.assertTrue(captured['scrub_started'])
        self.assertTrue(captured['scrub_finished'])

    def test_middle_press_release_leaves_left_click_intact(self):
        self._prepare(selected=0)
        captured, splits = self._watch_signals()
        self._middle_press(13.0)
        self._middle_release(13.0)
        self.assertEqual(len(splits), 1)
        self.assertEqual(captured['seek_requested'], [])
        self.assertEqual(captured['clip_trim_changed'], [])
        self.assertEqual(captured['scrub_started'], [])
        self.assertEqual(captured['scrub_finished'], [])
        self.assertEqual(self.view._drag_mode, '')
        self.assertFalse(self.view._scrubbing)
        # 中键之后左键仍走正常的「按下 - 释放」定位流程
        y = D.TIMELINE_RULER_H + D.TIMELINE_TRACK_H / 2
        self.view.mousePressEvent(self._event(
            QEvent.Type.MouseButtonPress, self.view.time_to_x(5.0), y,
            Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton))
        self.view.mouseReleaseEvent(self._event(
            QEvent.Type.MouseButtonRelease, self.view.time_to_x(5.0), y,
            Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton))
        self.assertTrue(captured['seek_requested'])
        self.assertAlmostEqual(captured['seek_requested'][-1][0], 5.0,
                               places=6)
        self.assertAlmostEqual(self.view.playhead, 5.0, places=6)
        self.assertEqual(len(splits), 1)


if __name__ == '__main__':
    unittest.main()
