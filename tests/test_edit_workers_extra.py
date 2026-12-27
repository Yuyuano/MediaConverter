"""剪辑相关 worker / converter 新增方法测试（不启动真实 FFmpeg）。"""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).parent))

from core.converter import MediaConverter  # noqa: E402
from core.export_plan import ExportPlan  # noqa: E402
from gui.workers.edit_export_worker import EditExportWorker  # noqa: E402
from gui.workers.info_worker import InfoWorker  # noqa: E402


class _Proc:
    def __init__(self, returncode=0, stderr='', on_communicate=None):
        self.returncode = returncode
        self.stderr = stderr
        self._on_communicate = on_communicate

    def communicate(self, timeout=None):
        if self._on_communicate is not None:
            self._on_communicate()
        return '', self.stderr

    def poll(self):
        return self.returncode

    def terminate(self):
        pass


class TestRunCommand(unittest.TestCase):

    def setUp(self):
        self.conv = MediaConverter()
        self.conv._ffmpeg_mgr.ffmpeg_path = '/fake/ffmpeg'

    def test_without_ffmpeg_rejected(self):
        self.conv._ffmpeg_mgr.ffmpeg_path = None
        self.assertFalse(self.conv.run_command(['ffmpeg'], 'in.mp4', 'out.mp4'))

    def test_delegates_to_run_ffmpeg_without_history(self):
        self.conv._run_ffmpeg = MagicMock(return_value=True)
        cmd = ['/fake/ffmpeg', '-i', 'in.mp4', 'out.mp4']
        self.assertTrue(self.conv.run_command(cmd, 'in.mp4', 'out.mp4'))
        args = self.conv._run_ffmpeg.call_args.args
        self.assertEqual(args[0], cmd)
        self.assertEqual(args[1], 'in.mp4')
        self.assertEqual(args[2], 'out.mp4')
        self.assertEqual(args[3], '.mp4')
        self.assertFalse(args[5], '高级导出不应写历史（参数无法被 ConvertOptions 完整表达）')


class TestExtractSubtitles(unittest.TestCase):

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix='mediaconverter-sub-')
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)
        self.conv = MediaConverter()
        self.conv._ffmpeg_mgr.ffmpeg_path = '/fake/ffmpeg'
        self.source = self.dir / 'in.mkv'
        self.source.write_bytes(b'x')
        self.target = self.dir / 'out.srt'

    def test_success_writes_file(self):
        def fake_popen(cmd, **_kwargs):
            self.assertIn('0:s:2', cmd)
            self.target.write_text('1\n', encoding='utf-8')
            return _Proc(0)
        with patch('core.converter.subprocess.Popen', side_effect=fake_popen):
            self.assertTrue(self.conv.extract_subtitles(
                str(self.source), 2, str(self.target)))

    def test_failure_returns_false(self):
        with patch('core.converter.subprocess.Popen',
                   return_value=_Proc(1, 'boom')):
            self.assertFalse(self.conv.extract_subtitles(
                str(self.source), 0, str(self.target)))

    def test_missing_ffmpeg(self):
        self.conv._ffmpeg_mgr.ffmpeg_path = None
        self.assertFalse(self.conv.extract_subtitles(
            str(self.source), 0, str(self.target)))


class TestSplitSegments(unittest.TestCase):

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix='mediaconverter-seg-')
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)
        self.conv = MediaConverter()
        self.conv._ffmpeg_mgr.ffmpeg_path = '/fake/ffmpeg'
        self.source = self.dir / 'in.mp4'
        self.source.write_bytes(b'x')
        self.out_dir = self.dir / 'parts'

    def test_success_returns_sorted_files(self):
        def fake_popen(cmd, **_kwargs):
            self.assertIn('-f', cmd)
            self.assertIn('segment', cmd)
            self.out_dir.mkdir(parents=True, exist_ok=True)
            # 真实 ffmpeg 写的是命令尾部给的临时 pattern（.mc-tmp-<token>_part_%03d.mp4），
            # split_segments 再把它们改名为最终名。这里照此模拟。
            pattern = cmd[-1]
            for index in (1, 0):
                Path(pattern.replace('%03d', f'{index:03d}')).write_bytes(b'x')
            return _Proc(0)
        with patch('core.converter.subprocess.Popen', side_effect=fake_popen):
            files = self.conv.split_segments(
                str(self.source), str(self.out_dir), 60)
        self.assertEqual([Path(f).name for f in files],
                         ['part_000.mp4', 'part_001.mp4'])

    def test_failure_returns_empty(self):
        with patch('core.converter.subprocess.Popen',
                   return_value=_Proc(1, 'boom')):
            self.assertEqual(self.conv.split_segments(
                str(self.source), str(self.out_dir), 60), [])

    def test_missing_input(self):
        self.assertEqual(self.conv.split_segments(
            str(self.dir / 'missing.mp4'), str(self.out_dir), 60), [])


class TestGetStreams(unittest.TestCase):

    def setUp(self):
        self.conv = MediaConverter()
        self.conv._ffprobe_mgr = None
        self.conv._probe = MagicMock()
        self.conv._probe.get_streams.return_value = [
            {'index': 0, 'type': 'video'}, {'index': 1, 'type': 'audio'}]

    def test_delegates_to_probe(self):
        self.assertEqual(len(self.conv.get_streams('in.mp4')), 2)
        self.conv._probe.get_streams.assert_called_once_with('in.mp4')

    def test_command_builder_property(self):
        self.assertIs(self.conv.command_builder, self.conv._cmd_builder)


class TestInfoWorkerLazyInit(unittest.TestCase):
    """编辑页 / 图片页的独立 converter 可能未 init()，InfoWorker 必须补一次。"""

    def setUp(self):
        self.converter = MagicMock()
        self.converter.ffmpeg_path = None
        self.converter.get_file_summary.return_value = {
            'valid': True, 'duration': 12.5}

        def _init():
            self.converter.ffmpeg_path = '/usr/bin/ffmpeg'
            return True
        self.converter.init.side_effect = _init
        self.worker = InfoWorker(self.converter, 'in.mp4')

    def test_initializes_once_before_probe(self):
        ready = []
        self.worker.info_ready.connect(
            lambda path, info: ready.append((path, info)))
        self.worker.run()
        self.converter.init.assert_called_once()
        self.assertEqual(ready[0][0], 'in.mp4')
        self.assertTrue(ready[0][1]['valid'])

    def test_skips_init_when_already_initialized(self):
        self.converter.ffmpeg_path = '/usr/bin/ffmpeg'
        ready = []
        self.worker.info_ready.connect(
            lambda path, info: ready.append((path, info)))
        self.worker.run()
        self.converter.init.assert_not_called()
        self.assertTrue(ready)


class TestInfoWorkerStreams(unittest.TestCase):
    """真实导入必须把音轨信息随摘要交给剪辑页，避免多段导出静音。"""

    def setUp(self):
        self.converter = MagicMock()
        self.converter.ffmpeg_path = '/usr/bin/ffmpeg'
        self.converter.get_file_summary.return_value = {
            'valid': True, 'duration': 12.5, 'width': 1280, 'height': 720}
        self.converter.get_streams.return_value = [
            {'index': 0, 'type': 'video', 'codec': 'h264'},
            {'index': 1, 'type': 'audio', 'codec': 'aac', 'language': 'chi'},
        ]

    def _run(self):
        worker = InfoWorker(self.converter, 'in.mp4')
        ready = []
        worker.info_ready.connect(lambda path, info: ready.append((path, info)))
        worker.run()
        return ready[0][1]

    def test_merges_streams_and_audio_codec_into_summary(self):
        info = self._run()
        self.assertTrue(info['valid'])
        self.assertEqual(info['duration'], 12.5)
        self.assertEqual(len(info['streams']), 2)
        self.assertEqual(info['audio_codec'], 'aac')

    def test_video_only_still_reports_empty_audio_codec(self):
        self.converter.get_streams.return_value = [
            {'index': 0, 'type': 'video', 'codec': 'h264'},
        ]
        info = self._run()
        self.assertEqual(info['streams'][0]['type'], 'video')
        self.assertEqual(info['audio_codec'], '')

    def test_stream_probe_failure_keeps_summary(self):
        self.converter.get_streams.side_effect = OSError('ffprobe unavailable')
        info = self._run()
        self.assertTrue(info['valid'])
        self.assertEqual(info['duration'], 12.5)
        self.assertNotIn('streams', info)

    def test_missing_get_streams_keeps_summary(self):
        class _SummaryOnly:
            ffmpeg_path = '/usr/bin/ffmpeg'

            @staticmethod
            def get_file_summary(_path):
                return {'valid': True, 'duration': 3.0}

        worker = InfoWorker(_SummaryOnly(), 'in.mp4')
        ready = []
        worker.info_ready.connect(lambda path, info: ready.append(info))
        worker.run()
        self.assertEqual(ready, [{'valid': True, 'duration': 3.0}])


class _SegmentsConverter:
    """只回传本次改名分段列表的 converter 替身。"""

    def __init__(self, produced):
        self.ffmpeg_path = '/fake/ffmpeg'
        self.produced = list(produced)
        self.received_out = None

    def set_callbacks(self, **_kwargs):
        pass

    def reset_callbacks(self, owner=None):
        pass

    def init(self):
        return True

    def run_command(self, cmd, input_file, output_file,
                    progress_duration=None, segments_out=None):
        self.received_out = segments_out
        if segments_out is not None:
            segments_out.extend(self.produced)
        return True


class TestEditExportWorkerSegments(unittest.TestCase):
    """F-004：worker 只使用 converter 回传的本次产物，不再 glob 目录。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix='mediaconverter-export-')
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)
        self.source = self.dir / 'in.mp4'
        self.source.write_bytes(b'src')
        self.pattern = str(self.dir / 'out_part_%03d.mp4')
        self.plan = ExportPlan(
            cmd=['/fake/ffmpeg', '-y', '-i', str(self.source),
                 '-f', 'segment', self.pattern],
            output_file=str(self.dir / 'out_part_000.mp4'),
            segment_pattern=self.pattern,
            duration=10.0,
        )

    def test_segments_ready_ignores_stale_segments_from_previous_run(self):
        old0 = self.dir / 'out_part_000.mp4'
        old1 = self.dir / 'out_part_001.mp4'
        old0.write_bytes(b'OLD0')
        old1.write_bytes(b'OLD1')
        produced = [str(old0)]
        converter = _SegmentsConverter(produced)
        worker = EditExportWorker(converter, self.plan, str(self.source))
        segments, done = [], []
        worker.segments_ready.connect(segments.append)
        worker.done.connect(lambda ok, path: done.append((ok, path)))
        worker.run()
        self.assertEqual(worker.converter.received_out is not None, True,
                         'run_command 必须收到分段结果输出参数')
        self.assertEqual(segments, [produced])
        self.assertEqual(done, [(True, str(old0))])
        self.assertEqual(old1.read_bytes(), b'OLD1', '旧分段不得被删除或混入结果')

    def test_segments_ready_fails_when_no_segment_produced(self):
        old0 = self.dir / 'out_part_000.mp4'
        old0.write_bytes(b'OLD0')
        converter = _SegmentsConverter([])
        worker = EditExportWorker(converter, self.plan, str(self.source))
        segments, done = [], []
        worker.segments_ready.connect(segments.append)
        worker.done.connect(lambda ok, path: done.append((ok, path)))
        worker.run()
        self.assertEqual(segments, [])
        self.assertEqual(done, [(False, '')])
        self.assertEqual(old0.read_bytes(), b'OLD0')


if __name__ == '__main__':
    unittest.main()
