"""针对 2026-12-09 审查报告修复项的回归测试。

都放在同一个文件里，避免再往各模块的测试文件里塞一次性用例。
"""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from core.command_builder import CommandBuilder
from core.converter import MediaConverter
from core.history import HistoryManager
from core.options import ConvertOptions
from core.probe import MediaProbe


class _TempCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix='mediaconverter-review-')
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)
        self.conv = MediaConverter()
        self.conv._ffmpeg_mgr.ffmpeg_path = '/fake/ffmpeg'
        self.conv._ffmpeg_mgr.ffprobe_path = '/fake/ffprobe'

    def _make(self, name: str, data: bytes = b'x') -> Path:
        path = self.dir / name
        path.write_bytes(data)
        return path


class TestConverterReviewRegressions(_TempCase):

    def test_gif_input_does_not_use_image_demuxer_options(self):
        """.gif 必须走普通视频分支：-loop 是 image2 的选项，gif demuxer 会报错。"""
        gif = self._make('anim.gif')
        cmd = self.conv.build_command(str(gif), str(self.dir / 'out.mp4'),
                                     ConvertOptions())
        self.assertIsNotNone(cmd)
        self.assertNotIn('-loop', cmd)

    def test_replace_audio_seeks_both_inputs_and_trims_output(self):
        video = self._make('in.mp4')
        audio = self._make('new.m4a')
        opts = ConvertOptions(start_time='00:00:02', trim_duration='2',
                              replace_audio_file=str(audio))
        cmd = self.conv.build_command(str(video), str(self.dir / 'out.mp4'), opts)
        self.assertIsNotNone(cmd)
        self.assertEqual(cmd.count('-ss'), 2, '视频与新音轨都要 -ss，否则音画错位')
        self.assertEqual(cmd.count('-i'), 2)
        # -t 必须在两个输入之后（输出侧选项），不能只作用于第一个输入
        last_input = max(i for i, part in enumerate(cmd) if part == '-i')
        self.assertGreater(cmd.index('-t'), last_input)

    def test_convert_rejects_output_equal_to_input(self):
        media = self._make('same.mp4')
        result = self.conv.convert(str(media), str(media), ConvertOptions())
        self.assertFalse(result)
        self.assertEqual(media.read_bytes(), b'x', '源文件不能被截断')

    def test_video_quality_is_clamped_to_51(self):
        cmd = self.conv.build_command(
            str(self._make('in.mp4')), str(self.dir / 'out.mp4'),
            ConvertOptions(quality=999, preset=None))
        self.assertIn('-crf', cmd)
        self.assertEqual(cmd[cmd.index('-crf') + 1], '51')

    def test_extra_args_applied_to_audio_output(self):
        cmd = self.conv.build_command(
            str(self._make('in.mp4')), str(self.dir / 'out.mp3'),
            ConvertOptions(extra_args=['-movflags', '+faststart']))
        self.assertIn('-movflags', cmd)

    def test_crop_runs_before_rotate(self):
        builder = CommandBuilder(self.conv._ffmpeg_mgr)
        opts = ConvertOptions(crop_w=100, crop_h=50, crop_x=1, crop_y=2, rotate=90)
        args = builder.build_video_opts('.mp4', opts)
        vf = args[args.index('-vf') + 1]
        self.assertLess(vf.index('crop='), vf.index('transpose='))

    def test_partial_output_cleanup_only_for_new_files(self):
        fresh = self._make('fresh.mp4', b'partial')
        MediaConverter._cleanup_partial_output(str(fresh), None)
        self.assertFalse(fresh.exists())
        existing = self._make('existing.mp4', b'keep')
        MediaConverter._cleanup_partial_output(str(existing), (1, 1))
        self.assertTrue(existing.exists())


class TestProbeCacheRegressions(_TempCase):

    def test_cache_invalidated_when_file_changes(self):
        media = self._make('media.mp4', b'a')
        probe = MediaProbe(self.conv._ffmpeg_mgr)
        with patch.object(MediaProbe, '_probe_raw', return_value={'duration': '1'}) as raw:
            probe.get_info(str(media))
            probe.get_info(str(media))
            self.assertEqual(raw.call_count, 1, '同一文件应命中缓存')
            media.write_bytes(b'changed-content')
            probe.get_info(str(media))
            self.assertEqual(raw.call_count, 2, '文件指纹变化后必须重新探测')


class TestHistoryReviewRegressions(_TempCase):

    def test_non_dict_entries_are_filtered(self):
        manager = HistoryManager()
        manager.history_dir = self.dir / 'history'
        manager.history_dir.mkdir(parents=True, exist_ok=True)
        manager.history_file = manager.history_dir / 'history.json'
        manager.history_file.write_text(
            '{"recent": ["oops", {"file": "a.mp4", "format": "mp4"}]}',
            encoding='utf-8')
        records = manager.load_history()
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]['file'], 'a.mp4')
        # 再写一条记录不能因为坏元素抛 AttributeError
        manager.add_record('b.mp4', 'mp4', ConvertOptions(), 'b_out.mp4')
        self.assertEqual(len(manager.load_history()), 2)

    def test_invalid_utf8_history_recovers_and_is_rewritten(self):
        """P0-1：非法 UTF-8 不能让每次转换都删成品，且坏文件要能被覆盖修复。"""
        manager = HistoryManager()
        manager.history_dir = self.dir / 'history'
        manager.history_file = manager.history_dir / 'history.json'
        manager.history_dir.mkdir(parents=True, exist_ok=True)
        manager.history_file.write_bytes(b'{"recent": [\xff\xfe]}')
        self.assertEqual(manager.load_history(), [])
        manager.add_record('ok.mp4', 'mp4', ConvertOptions(), 'ok_out.mp4')
        records = manager.load_history()
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]['file'], 'ok.mp4')

    @patch('subprocess.Popen')
    @patch('core.converter.MediaConverter.get_duration', return_value=60.0)
    def test_history_write_failure_keeps_successful_output(self, mock_dur, mock_popen):
        """P0-1：写历史抛异常不能把成功判成失败并删掉成品。"""
        output = self.dir / 'out.mp4'
        mock_proc = MagicMock()
        mock_proc.stdout = iter(['frame=1 time=00:00:01.00\n'])
        mock_proc.returncode = 0
        mock_proc.poll.return_value = 0

        def _produce(timeout=None):
            Path(mock_popen.call_args[0][0][-1]).write_bytes(b'x' * 4096)
            return 0

        mock_proc.wait.side_effect = _produce
        mock_popen.return_value = mock_proc
        self.conv.history = MagicMock()
        self.conv.history.add_record.side_effect = ValueError('history boom')

        cmd = ['/fake/ffmpeg', '-y', '-i', 'in.mp4', str(output)]
        result = self.conv._run_ffmpeg(
            cmd, 'in.mp4', str(output), '.mp4', ConvertOptions())

        self.assertTrue(result)
        self.assertTrue(output.is_file(), '历史写入失败不能删除已生成的成品')
        self.conv.history.add_record.assert_called_once()


if __name__ == '__main__':
    unittest.main()
