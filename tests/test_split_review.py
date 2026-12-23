"""独立 QA：真实 viewport 中键路径，以及音轨元数据 → 拆分 → 多段导出的闭环。"""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).parent))

from PyQt6.QtCore import QPointF, Qt  # noqa: E402
from PyQt6.QtTest import QTest  # noqa: E402
from PyQt6.QtWidgets import QApplication  # noqa: E402

from core.command_builder import CommandBuilder  # noqa: E402
from core.edit import EditModel, format_timecode  # noqa: E402
from core.options import ConvertOptions  # noqa: E402
from core.sequence import Sequence  # noqa: E402
from core.sequence_export import build_sequence_plan  # noqa: E402
from gui import design as D  # noqa: E402
from gui.pages.edit_page import EditPage  # noqa: E402
from gui.workers.info_worker import InfoWorker  # noqa: E402


class _PageConverter:
    ffmpeg_path = '/usr/bin/ffmpeg'
    ffprobe_path = '/usr/bin/ffprobe'

    @staticmethod
    def get_default_opts(_fmt, _media_type='video'):
        return ConvertOptions(quality=23, preset='medium')

    @staticmethod
    def get_keyframes(_path):
        return []


class _PlanManager:
    gpu_type = None
    gpu_status = None


class _PlanConverter:
    ffmpeg_path = '/usr/bin/ffmpeg'
    gpu_type = ''

    def __init__(self):
        self.command_builder = CommandBuilder(_PlanManager())


class TestViewportMiddleClickReachesPage(unittest.TestCase):
    """不只调用 mousePressEvent：走 QGraphicsView.viewport() 的真实 QTest 点击。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix='mediaconverter-split-review-')
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)
        self.page = EditPage(_PageConverter())
        self.addCleanup(self._destroy)
        self.page._start_timeline_workers = lambda: None
        self.page._preview_timer.stop()
        source = str(self.dir / 'a.mp4')
        Path(source).write_bytes(b'x')
        self.page._pool_info[source] = {
            'valid': True, 'duration': 10.0, 'width': 1280, 'height': 720,
            'fps': 30.0, 'audio_codec': 'aac',
            'streams': [{'index': 0, 'type': 'video', 'codec': 'h264'},
                        {'index': 1, 'type': 'audio', 'codec': 'aac'}],
        }
        self.page.media_pool.add_paths([source])
        self.assertTrue(self.page._append_clip(source))
        self.page.resize(1200, 850)
        self.page.show()
        QApplication.processEvents()
        self.page.timeline.set_px_per_sec(40.0)

    def _destroy(self):
        try:
            self.page._preview_timer.stop()
            self.page._play_timer.stop()
            self.page._pipeline = None
            self.page.close()
            self.page.deleteLater()
            QApplication.processEvents()
        except RuntimeError:
            pass

    def test_viewport_middle_click_splits_page_at_generated_time(self):
        timeline = self.page.timeline
        splits = []
        timeline.clip_split_requested.connect(splits.append)
        point = timeline.mapFromScene(QPointF(
            timeline.time_to_x(4.0),
            D.TIMELINE_RULER_H + D.TIMELINE_TRACK_H / 2))
        QTest.mouseClick(timeline.viewport(),
                         Qt.MouseButton.MiddleButton,
                         Qt.KeyboardModifier.NoModifier, point)
        QApplication.processEvents()
        self.assertEqual(len(splits), 1)
        self.assertAlmostEqual(splits[0], 4.0, places=5)
        clips = self.page._sequence.clips
        self.assertEqual(len(clips), 2)
        self.assertAlmostEqual(clips[0].end, 4.0, places=5)
        self.assertAlmostEqual(clips[1].start, 4.0, places=5)
        self.assertEqual(self.page._selected, 1)
        self.assertAlmostEqual(timeline.playhead, 4.0, places=5)


class TestAudioMetadataSplitExportChain(unittest.TestCase):
    """InfoWorker 合并音轨 → 片段元数据 → 拆分 → 多段导出命令闭环。"""

    def test_real_summary_streams_prevent_anullsrc_after_split(self):
        # build_sequence_plan 会校验源文件真实存在（P2 core #13），这里在临时目录
        # 建一个最小源文件；其余断言与结构保持不变（lead 授权最小修改）。
        tmp = tempfile.TemporaryDirectory(prefix='mediaconverter-split-export-')
        self.addCleanup(tmp.cleanup)
        source = str(Path(tmp.name) / 'src.mp4')
        Path(source).write_bytes(b'x')
        converter = MagicMock()
        converter.ffmpeg_path = '/usr/bin/ffmpeg'
        converter.get_file_summary.return_value = {
            'valid': True, 'duration': 3.0, 'width': 640, 'height': 360,
            'fps': 30.0,
        }
        converter.get_streams.return_value = [
            {'index': 0, 'type': 'video', 'codec': 'h264'},
            {'index': 1, 'type': 'audio', 'codec': 'aac'},
        ]
        worker = InfoWorker(converter, source)
        ready = []
        worker.info_ready.connect(lambda _path, info: ready.append(info))
        worker.run()
        info = ready[0]
        self.assertEqual(info['audio_codec'], 'aac')
        self.assertEqual([stream['type'] for stream in info['streams']],
                         ['video', 'audio'])

        clip = EditPage._clip_from_info(source, info)
        self.assertIsNotNone(clip)
        sequence = Sequence([clip])
        self.assertEqual(sequence.split_at(0.813), 1)
        self.assertEqual(sequence.total_duration(), 3.0)
        self.assertTrue(all(item.has_audio for item in sequence.clips))
        self.assertTrue(all(item.audio_codec == 'aac' for item in sequence.clips))

        plan = build_sequence_plan(
            _PlanConverter(), sequence.clips, 'out.mp4',
            EditModel(width=640, height=360, fps=30.0),
            quality=23, use_gpu=False)
        self.assertIsNotNone(plan)
        self.assertNotIn('anullsrc', plan.cmd)
        graph = plan.cmd[plan.cmd.index('-filter_complex') + 1]
        self.assertEqual(graph.count('setpts=PTS-STARTPTS'), 2)
        self.assertEqual(plan.cmd.count('-t'), 3)
        self.assertEqual(plan.cmd[-3:-1],
                         ['-t', format_timecode(sequence.total_duration())])


if __name__ == '__main__':
    unittest.main()
