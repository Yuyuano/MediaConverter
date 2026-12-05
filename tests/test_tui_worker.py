#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""TUI 业务层（tui.worker）纯逻辑测试

全部用例不启动界面、不依赖真实 FFmpeg：需要 converter 的地方用
MagicMock / 轻量假对象替代，因此可在无 ffmpeg 的机器上运行。
"""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

from core.options import ConvertOptions  # noqa: E402
from tui import i18n, worker  # noqa: E402
from tui.i18n import reset_language, set_language  # noqa: E402


def _converter() -> MagicMock:
    """构造一个只有默认参数的假 converter"""
    converter = MagicMock()
    converter.get_default_opts.side_effect = lambda fmt, media_type='video': {
        'video': ConvertOptions(quality=23, preset='medium'),
        'image': ConvertOptions(quality=85),
        'audio': ConvertOptions(audio_codec='libmp3lame', audio_bitrate='192k'),
    }[media_type]
    return converter


def _real(path) -> str:
    """比较路径前先归一化（CI runner 的 %TEMP% 是 8.3 短路径 RUNNER~1，realpath 展开成长名）"""
    return os.path.normcase(os.path.realpath(str(path)))


class TestMediaType(unittest.TestCase):
    """扩展名 → 媒体类型"""

    def test_video(self):
        self.assertEqual(worker.media_type_of('a.MP4'), 'video')
        self.assertEqual(worker.media_type_of('a.mkv'), 'video')
        self.assertEqual(worker.media_type_of('a.gif'), 'video')

    def test_image(self):
        self.assertEqual(worker.media_type_of('a.png'), 'image')
        self.assertEqual(worker.media_type_of('a.webp'), 'image')

    def test_audio(self):
        self.assertEqual(worker.media_type_of('a.mp3'), 'audio')
        self.assertEqual(worker.media_type_of('a.flac'), 'audio')

    def test_unknown(self):
        self.assertEqual(worker.media_type_of('a.txt'), '')
        self.assertEqual(worker.media_type_of('noext'), '')


class TestOutputPath(unittest.TestCase):
    """输出路径推导"""

    def test_same_dir_with_suffix(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / 'movie.mp4'
            source.write_bytes(b'')
            request = worker.ConvertRequest(
                input_file=str(source), media_type='video', output_format='mkv')
            self.assertEqual(_real(worker.output_path(request)), _real(Path(tmp) / 'movie_converted.mkv'))

    def test_custom_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / 'movie.mp4'
            source.write_bytes(b'')
            out_dir = Path(tmp) / 'out'
            out_dir.mkdir()
            request = worker.ConvertRequest(
                input_file=str(source), media_type='video', output_format='mp4',
                output_dir=str(out_dir))
            self.assertEqual(_real(worker.output_path(request)), _real(out_dir / 'movie_converted.mp4'))
            self.assertTrue(worker.is_output_dir_valid(request))

    def test_invalid_dir_falls_back_to_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / 'movie.mp4'
            source.write_bytes(b'')
            request = worker.ConvertRequest(
                input_file=str(source), media_type='video', output_format='mp4',
                output_dir='..\\escape')
            self.assertEqual(_real(worker.output_path(request)), _real(Path(tmp) / 'movie_converted.mp4'))
            self.assertFalse(worker.is_output_dir_valid(request))

    def test_explicit_output_file_wins(self):
        request = worker.ConvertRequest(
            input_file='a.mp4', output_format='mkv', output_file='C:/x/custom.mkv')
        self.assertEqual(worker.output_path(request), 'C:/x/custom.mkv')

    def test_unique_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / 'a_converted.mp4'
            self.assertEqual(worker.unique_path(str(target)), str(target))
            target.write_bytes(b'')
            self.assertEqual(worker.unique_path(str(target)), str(Path(tmp) / 'a_converted_1.mp4'))


class TestBuildOptions(unittest.TestCase):
    """UI 原始值 → ConvertOptions"""

    def setUp(self):
        self.converter = _converter()

    def _video_options(self, **overrides):
        request = worker.ConvertRequest(
            input_file='a.mp4', media_type='video', output_format='mp4',
            options=dict(overrides))
        return worker.build_options(self.converter, request)

    def test_defaults_kept_when_empty(self):
        """空 UI 值保持 GUI 同款默认参数"""
        opts = self._video_options()
        self.assertEqual(opts.quality, 23)
        self.assertEqual(opts.preset, 'medium')
        self.assertIsNone(opts.width)

    def test_resolution_preset(self):
        opts = self._video_options(resolution='1080p')
        self.assertEqual((opts.width, opts.height), (1920, 1080))

    def test_custom_size(self):
        opts = self._video_options(resolution='custom', width='1280', height='720')
        self.assertEqual((opts.width, opts.height), (1280, 720))

    def test_video_basic_params(self):
        opts = self._video_options(
            fps='29.97', quality='18', bitrate='2M', codec='libx264',
            preset='slow', use_gpu=True, start_time='00:00:10', trim_duration='30',
            audio_codec='aac', audio_bitrate='128k',
            stream_copy=True, remove_audio=True, rotate='90', flip_h=True, flip_v=True,
            crop_w='640', crop_h='480', crop_x='10', crop_y='20',
        )
        self.assertEqual(opts.fps, 29.97)
        self.assertEqual(opts.quality, 18)
        self.assertEqual(opts.bitrate, '2M')
        self.assertEqual(opts.codec, 'libx264')
        self.assertEqual(opts.preset, 'slow')
        self.assertTrue(opts.use_gpu)
        self.assertEqual(opts.start_time, '00:00:10')
        self.assertEqual(opts.trim_duration, '30')
        self.assertEqual(opts.audio_codec, 'aac')
        self.assertEqual(opts.audio_bitrate, '128k')
        self.assertTrue(opts.stream_copy)
        self.assertTrue(opts.remove_audio)
        self.assertEqual(opts.rotate, 90)
        self.assertTrue(opts.flip_h)
        self.assertTrue(opts.flip_v)
        self.assertEqual((opts.crop_w, opts.crop_h, opts.crop_x, opts.crop_y),
                         (640, 480, 10, 20))

    def test_invalid_values_ignored(self):
        """非法数值不抛异常，字段保持默认"""
        opts = self._video_options(fps='abc', quality='x', width='', crop_w='0', crop_h='0')
        self.assertIsNone(opts.fps)
        self.assertEqual(opts.quality, 23)
        self.assertIsNone(opts.width)
        self.assertIsNone(opts.crop_w)

    def test_image_options(self):
        request = worker.ConvertRequest(
            input_file='a.png', media_type='image', output_format='jpg',
            options={'img_quality': '90', 'img_width': '800', 'img_height': '600'})
        opts = worker.build_options(self.converter, request)
        self.assertEqual(opts.quality, 90)
        self.assertEqual(opts.width, 800)
        self.assertEqual(opts.height, 600)

    def test_audio_options(self):
        request = worker.ConvertRequest(
            input_file='a.wav', media_type='audio', output_format='mp3',
            options={'audio_codec': 'libmp3lame', 'audio_bitrate': '320k'})
        opts = worker.build_options(self.converter, request)
        self.assertEqual(opts.audio_codec, 'libmp3lame')
        self.assertEqual(opts.audio_bitrate, '320k')

    def test_output_dir_copied(self):
        request = worker.ConvertRequest(
            input_file='a.mp4', media_type='video', output_format='mp4',
            output_dir='C:/out', options={})
        self.assertEqual(worker.build_options(self.converter, request).output_dir, 'C:/out')


class TestEvents(unittest.TestCase):
    """工作线程事件回调"""

    def test_all_events_forwarded(self):
        calls = {}
        events = worker.Events(
            log=lambda level, msg: calls.setdefault('log', (level, msg)),
            progress=lambda line: calls.setdefault('progress', line),
            progress_pct=lambda pct: calls.setdefault('pct', pct),
            eta=lambda text: calls.setdefault('eta', text),
            phase=lambda phase: calls.setdefault('phase', phase),
            task_done=lambda tid, path, ok: calls.setdefault('task', (tid, path, ok)),
            all_done=lambda done, total: calls.setdefault('all', (done, total)),
        )
        events.emit_log('error', 'boom')
        events.emit_progress('frame=1')
        events.emit_pct(120)   # 越界百分比应被夹紧
        events.emit_eta('00:10')
        events.emit_phase('convert')
        events.emit_task_done(1, 'a.mp4', True)
        events.emit_all_done(2, 3)

        self.assertEqual(calls['log'], ('error', 'boom'))
        self.assertEqual(calls['progress'], 'frame=1')
        self.assertEqual(calls['pct'], 100)
        self.assertEqual(calls['eta'], '00:10')
        self.assertEqual(calls['phase'], 'convert')
        self.assertEqual(calls['task'], (1, 'a.mp4', True))
        self.assertEqual(calls['all'], (2, 3))

    def test_empty_events_are_noops(self):
        """未设置回调时不应抛异常"""
        events = worker.Events()
        events.emit_log('info', 'x')
        events.emit_progress('x')
        events.emit_pct(1)
        events.emit_eta('x')
        events.emit_phase('x')
        events.emit_task_done(1, 'x', False)
        events.emit_all_done(0, 0)


class TestConversion(unittest.TestCase):
    """转换编排（converter 用 MagicMock）"""

    def _request(self, **kwargs):
        defaults = dict(input_file='in.mp4', media_type='video', output_format='mkv',
                        options={})
        defaults.update(kwargs)
        return worker.ConvertRequest(**defaults)

    def test_run_conversion_success(self):
        converter = _converter()
        converter.ffmpeg_path = 'ffmpeg.exe'
        converter.convert.return_value = True
        events = worker.Events()
        ok = worker.run_conversion(converter, self._request(), events)
        self.assertTrue(ok)
        converter.convert.assert_called_once()
        args = converter.convert.call_args.args
        self.assertEqual(args[0], 'in.mp4')
        self.assertTrue(args[1].endswith('in_converted.mkv'))
        self.assertIsInstance(args[2], ConvertOptions)
        converter.set_callbacks.assert_called_once()
        converter.reset_callbacks.assert_called_once()

    def test_run_conversion_failure(self):
        converter = _converter()
        converter.ffmpeg_path = 'ffmpeg.exe'
        converter.convert.return_value = False
        self.assertFalse(worker.run_conversion(converter, self._request(), worker.Events()))

    def test_run_conversion_without_ffmpeg(self):
        """未找到 FFmpeg 时直接失败，不调用 convert"""
        converter = _converter()
        converter.ffmpeg_path = None
        converter.init.return_value = False
        self.assertFalse(worker.run_conversion(converter, self._request(), worker.Events()))
        converter.convert.assert_not_called()

    def test_run_batch_counts(self):
        converter = _converter()
        converter.ffmpeg_path = 'ffmpeg.exe'
        converter.convert.return_value = True
        requests = [
            worker.ConvertRequest(input_file='a.mp4', output_format='mkv', options={}),
            worker.ConvertRequest(input_file='b.mp4', output_format='mkv', options={}),
        ]
        self.assertEqual(worker.run_batch(converter, requests, worker.Events()), (2, 2))

    def test_run_batch_partial_failure(self):
        converter = _converter()
        converter.ffmpeg_path = 'ffmpeg.exe'
        converter.convert.side_effect = [True, False]
        requests = [
            worker.ConvertRequest(input_file='a.mp4', output_format='mkv', options={}),
            worker.ConvertRequest(input_file='b.mp4', output_format='mkv', options={}),
        ]
        success, total = worker.run_batch(converter, requests, worker.Events())
        self.assertEqual(total, 2)
        self.assertEqual(success, 1)

    def test_run_batch_empty(self):
        converter = _converter()
        self.assertEqual(worker.run_batch(converter, [], worker.Events()), (0, 0))

    def test_command_preview(self):
        converter = _converter()
        converter.build_command.return_value = ['ffmpeg', '-i', 'in.mp4', 'out.mkv']
        self.assertEqual(
            worker.command_preview(converter, self._request()),
            ['ffmpeg', '-i', 'in.mp4', 'out.mkv'],
        )

    def test_command_preview_none(self):
        converter = _converter()
        converter.build_command.return_value = None
        self.assertIsNone(worker.command_preview(converter, self._request()))

    def test_bootstrap_reports_runtime(self):
        converter = _converter()
        converter.init.return_value = True
        converter.ffmpeg_path = 'ffmpeg.exe'
        converter.gpu_type = 'nvidia'
        converter.gpu_name = 'RTX 3060'
        result = worker.bootstrap(converter, worker.Events())
        self.assertTrue(result['ok'])
        self.assertEqual(result['gpu_type'], 'nvidia')
        self.assertEqual(result['gpu_name'], 'RTX 3060')
        converter.reset_callbacks.assert_called_once()


class TestProbeAndHistory(unittest.TestCase):
    """文件探测 / 黑边检测 / 历史读取"""

    def test_probe_missing_file(self):
        result = worker.probe_file(MagicMock(), 'C:/definitely/missing.mp4')
        self.assertFalse(result['valid'])
        self.assertEqual(result['reason'], 'missing')

    def test_probe_unsupported_type(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'note.txt'
            path.write_text('x', encoding='utf-8')
            result = worker.probe_file(MagicMock(), str(path))
            self.assertFalse(result['valid'])
            self.assertEqual(result['reason'], 'unsupported')

    def test_probe_not_ready(self):
        """初始化未完成（ffprobe 未解析）时明确回报 not-ready"""
        converter = MagicMock()
        converter.ffprobe_path = None
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'a.mp4'
            path.write_bytes(b'')
            result = worker.probe_file(converter, str(path))
        self.assertFalse(result['valid'])
        self.assertEqual(result['reason'], 'not-ready')

    def test_probe_valid(self):
        converter = MagicMock()
        converter.get_file_summary.return_value = {'valid': True, 'codec': 'H264'}
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'a.mp4'
            path.write_bytes(b'')
            self.assertEqual(worker.probe_file(converter, str(path))['codec'], 'H264')

    def test_probe_failure(self):
        converter = MagicMock()
        converter.get_file_summary.return_value = {'valid': False}
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'a.mp4'
            path.write_bytes(b'')
            self.assertEqual(worker.probe_file(converter, str(path))['reason'], 'probe-failed')

    def test_detect_crop(self):
        converter = MagicMock()
        converter.detect_crop.return_value = {'w': 1920, 'h': 1080, 'x': 0, 'y': 0}
        self.assertEqual(worker.detect_crop(converter, 'a.mp4')['w'], 1920)

    def test_detect_crop_error_returns_none(self):
        converter = MagicMock()
        converter.detect_crop.side_effect = RuntimeError('boom')
        self.assertIsNone(worker.detect_crop(converter, 'a.mp4'))

    def test_history_rows(self):
        converter = MagicMock()
        converter.history.get_recent.return_value = [{'file': 'a.mp4'}]
        self.assertEqual(worker.history_rows(converter, 5), [{'file': 'a.mp4'}])

    def test_history_rows_error_returns_empty(self):
        converter = MagicMock()
        converter.history.get_recent.side_effect = OSError('boom')
        self.assertEqual(worker.history_rows(converter), [])

    def test_summary_lines(self):
        info = {
            'valid': True, 'codec': 'h264', 'width': 1920, 'height': 1080,
            'duration': 12.34, 'size_mb': 5.678, 'bitrate': 2_000_000, 'fps': 29.97,
        }
        lines = dict(worker.summary_lines(info))
        self.assertEqual(lines['codec'], 'h264')
        self.assertEqual(lines['resolution'], '1920×1080')
        self.assertEqual(lines['fps'], '29.97')
        self.assertEqual(lines['size_mb'], '5.68')

    def test_summary_lines_invalid(self):
        self.assertEqual(worker.summary_lines({'valid': False}), [])


class TestFfmpegSetupWrappers(unittest.TestCase):
    """FFmpeg 检测/安装的 UI 包装（业务委托到 core.ffmpeg_setup）"""

    def setUp(self):
        reset_language()

    def test_detect_ffmpeg_info_delegates(self):
        with patch('core.ffmpeg_setup.detect_ffmpeg',
                   return_value={'path': 'x', 'source': 'system', 'winget': True}):
            self.assertEqual(worker.detect_ffmpeg_info()['source'], 'system')

    def test_should_prompt_delegates(self):
        with patch('core.ffmpeg_setup.should_prompt_install', return_value=True):
            self.assertTrue(worker.should_prompt_install())

    def test_mark_prompted_delegates(self):
        with patch('core.ffmpeg_setup.mark_prompted') as mark:
            worker.mark_install_prompted('skipped')
        mark.assert_called_once_with('skipped')

    def test_winget_hint_contains_package(self):
        self.assertIn('winget install', worker.winget_install_hint())
        self.assertIn('Gyan.FFmpeg', worker.winget_install_hint())

    def test_source_labels(self):
        set_language('zh')
        self.assertEqual(worker.ffmpeg_source_label('system'), '本机已安装')
        self.assertEqual(worker.ffmpeg_source_label('bundled'), '程序内置')
        set_language('en')
        self.assertEqual(worker.ffmpeg_source_label('system'), 'Installed on this PC')
        self.assertEqual(worker.ffmpeg_source_label(None), 'Unknown source')

    def test_install_ffmpeg_success_reinitializes(self):
        converter = MagicMock()
        converter.ffmpeg_path = 'ffmpeg.exe'
        converter.gpu_type = None
        converter.gpu_name = ''
        converter.init.return_value = True
        with patch('core.ffmpeg_setup.install_ffmpeg_via_winget', return_value=True), \
                patch('tui.worker.detect_ffmpeg_info', return_value={'source': 'system'}):
            result = worker.install_ffmpeg(converter, worker.Events())
        self.assertTrue(result['installed'])
        self.assertTrue(result['ok'])
        converter.init.assert_called_once()

    def test_install_ffmpeg_failure(self):
        converter = MagicMock()
        converter.ffmpeg_path = None
        logs = []
        events = worker.Events(log=lambda level, msg: logs.append((level, msg)))
        with patch('core.ffmpeg_setup.install_ffmpeg_via_winget', return_value=False):
            result = worker.install_ffmpeg(converter, events)
        self.assertFalse(result['installed'])
        self.assertFalse(result['ok'])
        self.assertTrue(any(level == 'error' for level, _ in logs))


class TestBatchParsing(unittest.TestCase):
    """批量文本解析"""

    def test_parse_existing_and_invalid(self):
        with tempfile.TemporaryDirectory() as tmp:
            first = Path(tmp) / 'a.mp4'
            second = Path(tmp) / 'b.mp4'
            first.write_bytes(b'')
            second.write_bytes(b'')
            text = f'"{first}"\n\n{second}\n{second}\nC:/missing.mp4\n'
            requests, invalid = worker.batch_requests_from_text(
                text, 'video', 'mkv', {'quality': '18'}, str(tmp))
        self.assertEqual([r.input_file for r in requests], [str(first), str(second)])
        self.assertEqual(len(invalid), 1)
        self.assertEqual(requests[0].output_format, 'mkv')
        self.assertEqual(requests[0].options, {'quality': '18'})
        self.assertEqual(requests[0].output_dir, str(tmp))
        self.assertEqual(requests[0].media_type, 'video')

    def test_empty_text(self):
        requests, invalid = worker.batch_requests_from_text('', 'video', 'mp4', {})
        self.assertEqual(requests, [])
        self.assertEqual(invalid, [])


class TestPhaseLabels(unittest.TestCase):
    """阶段文案中英成对"""

    def setUp(self):
        # 环境变量优先于 set_language，测试前必须清掉，避免受其它测试影响
        os.environ.pop(i18n.LANGUAGE_ENV, None)
        reset_language()

    def tearDown(self):
        os.environ.pop(i18n.LANGUAGE_ENV, None)
        reset_language()

    def test_phase_labels(self):
        set_language('zh')
        self.assertEqual(worker.phase_label('convert'), '正在转换…')
        set_language('en')
        self.assertEqual(worker.phase_label('convert'), 'Converting…')

    def test_unknown_phase_passthrough(self):
        self.assertEqual(worker.phase_label('custom-phase'), 'custom-phase')


if __name__ == '__main__':
    unittest.main()
