"""2026-12 审查报告 converter 域回归测试（P1 + P2）。

覆盖：临时输出+成功后替换（P1 #4）、validate_output_dir 返回值使用（P1 #2）、
输出==输入/硬链接（P1 #3a/#5）、extra_args 悬空标志（P1 #6）、进度解析（P1 #7）、
绝对超时上限（P1 #8）、stdin DEVNULL（P1 #9）、错误行有界（P1 #10）、
子进程登记/收尸/清理（P2 #1-#5）、回调隔离与日志清洗（P2 #7/#16）、
run_command 校验（P2 #8）、returncode None 失败（P2 #9）、
extra_args 位置（P2 #15）、estimate_output_size 防护（P2 #18）、
_flatten_info 容错（P2 #19）、GPU 缓存/告警锁（P2 #20）、WMI CSV（P2 #21）、
指纹告警（P2 #22）、扩展名白名单/isfile（P2 #23）、并发写保护（P2 #24）、
路径规范化（P2 #25）、失败探测负缓存（P2 #26）、cleanup 不 wait（P2 GUI #7）、
queue id/去重/重入/回调/作用域取消（P2 core #6/#7）。
"""
import math
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).parent))

from isolation import DataRootIsolation  # noqa: E402

import core.converter as converter_mod  # noqa: E402
from core.converter import MediaConverter, _same_file, _sanitize_log_text  # noqa: E402
from core.ffmpeg import (  # noqa: E402
    FFmpegManager, GPUStatus, GPU_OK, _parse_wmic_csv, clear_gpu_cache,
)
from core.options import ConvertOptions  # noqa: E402
from core.probe import MediaProbe  # noqa: E402
from core.progress_parser import ProgressParser  # noqa: E402
from core.queue import ConversionQueue  # noqa: E402
from core.validators import (  # noqa: E402
    parse_size, validate_extra_args, validate_output_dir, validate_output_path,
)
from core.validators import validate_output_filename  # noqa: E402

_ISOLATION = DataRootIsolation()


def setUpModule():
    _ISOLATION.start()


def tearDownModule():
    _ISOLATION.stop()


_UNSET = object()


class _FakeProc:
    """最小 Popen 替身：可配置 stdout 行、返回码与 wait 时的动作。"""

    def __init__(self, returncode=0, lines=(), on_wait=None, poll_value=_UNSET):
        self.stdout = iter(list(lines))
        self.stderr = None
        self.stdin = None
        self.returncode = returncode
        self._on_wait = on_wait
        self._poll_value = poll_value
        self.wait_calls = []
        self.terminate_calls = 0
        self.kill_calls = 0
        self.closed = False

    def poll(self):
        if self._poll_value is not _UNSET:
            return self._poll_value
        return self.returncode

    def terminate(self):
        self.terminate_calls += 1

    def kill(self):
        self.kill_calls += 1

    def wait(self, timeout=None):
        self.wait_calls.append(timeout)
        if self._on_wait is not None:
            self._on_wait()
        return self.returncode

    def communicate(self, timeout=None):
        if self._on_wait is not None:
            self._on_wait()
        return '', ''


class _TempCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix='mediaconverter-review-conv-')
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)
        self.conv = MediaConverter()
        self.conv._ffmpeg_mgr.ffmpeg_path = '/fake/ffmpeg'
        self.conv._ffmpeg_mgr.ffprobe_path = '/fake/ffprobe'
        self.conv.history = MagicMock()

    def _make(self, name: str, data: bytes = b'x') -> Path:
        path = self.dir / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path


# ──────────────────────────────────────────────────────────────────────
# P1 #2 validate_output_dir 返回值必须真正约束输出路径
# ──────────────────────────────────────────────────────────────────────


class TestOutputDirConstraint(_TempCase):

    def test_convert_rejects_output_outside_output_dir(self):
        src = self._make('in.mp4')
        allowed = self.dir / 'outputs'
        allowed.mkdir()
        outside = self.dir / 'outside.mp4'
        with patch.object(self.conv, '_run_ffmpeg') as run:
            result = self.conv.convert(
                str(src), str(outside),
                ConvertOptions(output_dir=str(allowed)))
        self.assertFalse(result)
        run.assert_not_called()
        self.assertFalse(outside.exists())

    def test_convert_accepts_output_inside_output_dir(self):
        src = self._make('in.mp4')
        allowed = self.dir / 'outputs'
        allowed.mkdir()
        target = allowed / 'out.mp4'
        with patch.object(self.conv, '_run_ffmpeg', return_value=True):
            result = self.conv.convert(
                str(src), str(target),
                ConvertOptions(output_dir=str(allowed)))
        self.assertTrue(result)

    def test_build_command_rejects_output_outside_output_dir(self):
        src = self._make('in.mp4')
        allowed = self.dir / 'outputs'
        allowed.mkdir()
        self.assertIsNone(self.conv.build_command(
            str(src), str(self.dir / 'outside.mp4'),
            ConvertOptions(output_dir=str(allowed))))

    def test_build_command_accepts_output_inside_output_dir(self):
        src = self._make('in.mp4')
        allowed = self.dir / 'outputs'
        allowed.mkdir()
        cmd = self.conv.build_command(
            str(src), str(allowed / 'out.mp4'),
            ConvertOptions(output_dir=str(allowed)))
        self.assertIsNotNone(cmd)
        self.assertEqual(cmd[-1], str(allowed / 'out.mp4'))

    def test_relative_output_without_output_dir_still_allowed(self):
        """兼容既有调用：未指定 output_dir 时相对输出路径仍可用（会被规范化）"""
        src = self._make('in.mp4')
        cmd = self.conv.build_command(str(src), 'out.mp4', ConvertOptions())
        self.assertIsNotNone(cmd)
        self.assertTrue(os.path.isabs(cmd[-1]))
        self.assertEqual(cmd[-1], os.path.abspath('out.mp4'))

    def test_validate_output_dir_allowed_root(self):
        root = self.dir / 'root'
        root.mkdir()
        inside = root / 'sub'
        inside.mkdir()
        outside = self.dir / 'other'
        outside.mkdir()
        self.assertIsNotNone(validate_output_dir(str(inside), allowed_root=str(root)))
        self.assertIsNone(validate_output_dir(str(outside), allowed_root=str(root)))

    def test_validate_output_path_rejects_reserved_and_traversal(self):
        self.assertIsNone(validate_output_path(str(self.dir / 'CON.mp4')))
        self.assertIsNone(validate_output_path(str(self.dir / 'nul.png')))
        self.assertIsNone(validate_output_path(os.path.join(str(self.dir), '..', 'x.mp4')))
        self.assertFalse(validate_output_filename('COM1.txt'))
        self.assertFalse(validate_output_filename('aux'))
        self.assertTrue(validate_output_filename('normal.mp4'))

    def test_validate_output_dir_rejects_reserved_and_unc(self):
        self.assertIsNone(validate_output_dir(str(self.dir / 'CON')))
        self.assertIsNone(validate_output_dir(r'\\server\share\out'))


# ──────────────────────────────────────────────────────────────────────
# P1 #3a / P1 #5 / P2 #8 / P2 #23：路径与命令校验
# ──────────────────────────────────────────────────────────────────────


class TestRunCommandValidation(_TempCase):

    def test_rejects_output_equal_to_input(self):
        media = self._make('same.mp4', b'video')
        cmd = ['/fake/ffmpeg', '-y', '-i', str(media), str(media)]
        with patch.object(self.conv, '_run_ffmpeg') as run:
            self.assertFalse(self.conv.run_command(cmd, str(media), str(media)))
        run.assert_not_called()
        self.assertEqual(media.read_bytes(), b'video')

    def test_rejects_cmd_input_equal_to_output(self):
        src = self._make('in.mp4')
        out = self._make('out.mp4', b'old')
        cmd = ['/fake/ffmpeg', '-y', '-i', str(out), str(out)]
        with patch.object(self.conv, '_run_ffmpeg') as run:
            self.assertFalse(self.conv.run_command(cmd, str(src), str(out)))
        run.assert_not_called()
        self.assertEqual(out.read_bytes(), b'old')

    def test_rejects_foreign_ffmpeg(self):
        src = self._make('in.mp4')
        out = self.dir / 'out.mp4'
        cmd = ['/usr/bin/evil', '-y', '-i', str(src), str(out)]
        with patch.object(self.conv, '_run_ffmpeg') as run:
            self.assertFalse(self.conv.run_command(cmd, str(src), str(out)))
        run.assert_not_called()

    def test_rejects_unknown_output_ext(self):
        src = self._make('in.mp4')
        out = self.dir / 'out.xyz'
        cmd = ['/fake/ffmpeg', '-y', '-i', str(src), str(out)]
        with patch.object(self.conv, '_run_ffmpeg') as run:
            self.assertFalse(self.conv.run_command(cmd, str(src), str(out)))
        run.assert_not_called()

    def test_rejects_non_list_cmd(self):
        src = self._make('in.mp4')
        self.assertFalse(self.conv.run_command('ffmpeg -y', str(src), str(self.dir / 'o.mp4')))

    def test_hardlink_alias_rejected(self):
        """硬链接别名与源文件是同一文件（samefile），不能放行 -y 截断"""
        media = self._make('origin.mp4', b'video')
        alias = self.dir / 'alias.mp4'
        try:
            os.link(media, alias)
        except (OSError, NotImplementedError):
            self.skipTest('当前文件系统不支持硬链接')
        self.assertTrue(_same_file(str(media), str(alias)))
        self.assertFalse(self.conv.convert(str(media), str(alias), ConvertOptions()))
        self.assertIsNone(self.conv.build_command(str(media), str(alias), ConvertOptions()))
        self.assertEqual(media.read_bytes(), b'video')


class TestInputOutputWhitelist(_TempCase):

    def test_directory_as_input_rejected(self):
        folder = self.dir / 'dir.mp4'
        folder.mkdir()
        out = self.dir / 'out.mp4'
        self.assertFalse(self.conv.convert(str(folder), str(out), ConvertOptions()))
        self.assertIsNone(self.conv.build_command(str(folder), str(out), ConvertOptions()))

    def test_unknown_output_ext_rejected(self):
        src = self._make('in.mp4')
        out = self.dir / 'out.unknown'
        errs = []
        self.conv.set_callbacks(on_log=lambda lvl, msg: errs.append((lvl, msg)))
        self.assertFalse(self.conv.convert(str(src), str(out), ConvertOptions()))
        self.assertIsNone(self.conv.build_command(str(src), str(out), ConvertOptions()))
        self.assertTrue(any('不支持' in msg for _, msg in errs))

    def test_known_output_exts_allowed(self):
        src = self._make('in.mp4')
        for ext in ('.mp4', '.mkv', '.gif', '.jpg', '.mp3', '.MP4'):
            cmd = self.conv.build_command(
                str(src), str(self.dir / f'out{ext}'), ConvertOptions())
            self.assertIsNotNone(cmd, ext)
            self.assertEqual(cmd[-1], str(self.dir / f'out{ext}'))

    def test_paths_normalized_to_absolute(self):
        src = self._make('in.mp4')
        cmd = self.conv.build_command(str(src), str(self.dir / 'out.mp4'), ConvertOptions())
        self.assertEqual(cmd[cmd.index('-i') + 1], os.path.abspath(str(src)))
        self.assertEqual(cmd[-1], os.path.abspath(str(self.dir / 'out.mp4')))

    def test_dash_prefixed_output_not_treated_as_option(self):
        src = self._make('in.mp4')
        cmd = self.conv.build_command(str(src), '-dash.mp4', ConvertOptions())
        self.assertIsNotNone(cmd)
        self.assertFalse(cmd[-1].startswith('-'))
        self.assertEqual(cmd[-1], os.path.abspath('-dash.mp4'))


# ──────────────────────────────────────────────────────────────────────
# P1 #4：-y 不再截断旧输出（临时输出 + 成功后 os.replace）
# ──────────────────────────────────────────────────────────────────────


class TestAtomicOutputReplacement(_TempCase):

    def _popen_factory(self, proc_factory, captured):
        def fake_popen(cmd, **kwargs):
            captured.append((list(cmd), dict(kwargs)))
            return proc_factory(cmd)
        return fake_popen

    def test_failed_conversion_preserves_existing_output(self):
        src = self._make('in.mp4', b'source')
        out = self._make('out.mp4', b'OLD-CONTENT')
        captured = []
        proc = _FakeProc(returncode=1, lines=['Error: invalid data\n'])
        with patch('core.converter.subprocess.Popen', side_effect=self._popen_factory(lambda cmd: proc, captured)), \
                patch.object(self.conv, 'get_duration', return_value=10.0):
            result = self.conv.convert(str(src), str(out), ConvertOptions())
        self.assertFalse(result)
        self.assertEqual(out.read_bytes(), b'OLD-CONTENT', '失败不能破坏旧输出')
        written_target = captured[0][0][-1]
        self.assertNotEqual(os.path.normcase(os.path.abspath(written_target)),
                            os.path.normcase(os.path.abspath(str(out))))
        self.assertIn('.mc-tmp-', os.path.basename(written_target))
        self.assertFalse(os.path.exists(written_target), '失败后临时文件必须清理')
        self.assertEqual(list(self.dir.glob('.*mc-tmp*')), [])

    def test_successful_conversion_replaces_existing_output(self):
        src = self._make('in.mp4', b'source')
        out = self._make('out.mp4', b'OLD-CONTENT')
        captured = []

        def make_proc(cmd):
            return _FakeProc(
                returncode=0,
                lines=['frame=1 time=00:00:01.00 speed=1.0x\n'],
                on_wait=lambda: Path(cmd[-1]).write_bytes(b'NEW-CONTENT'))

        with patch('core.converter.subprocess.Popen', side_effect=self._popen_factory(make_proc, captured)), \
                patch.object(self.conv, 'get_duration', return_value=10.0):
            result = self.conv.convert(str(src), str(out), ConvertOptions())
        self.assertTrue(result)
        self.assertEqual(out.read_bytes(), b'NEW-CONTENT')
        self.assertEqual(list(self.dir.glob('.*mc-tmp*')), [])
        self.assertEqual(self.conv.history.add_record.call_count, 1)
        self.assertEqual(self.conv.history.add_record.call_args.args[3], str(out))

    def test_empty_output_with_rc0_preserves_existing_output(self):
        """rc==0 但只写出容器头（stderr 报空输出）必须失败且不覆盖旧成品。"""
        src = self._make('in.mp4', b'source')
        out = self._make('out.mp4', b'OLD-CONTENT')
        captured = []

        def make_proc(cmd):
            return _FakeProc(
                returncode=0,
                lines=['[out#0/mp4 @ 0x1] Output file is empty, nothing was encoded\n'],
                on_wait=lambda: Path(cmd[-1]).write_bytes(b'\x00' * 262))

        with patch('core.converter.subprocess.Popen',
                   side_effect=self._popen_factory(make_proc, captured)), \
                patch.object(self.conv, 'get_duration', return_value=10.0):
            result = self.conv.convert(str(src), str(out), ConvertOptions())
        self.assertFalse(result)
        self.assertEqual(out.read_bytes(), b'OLD-CONTENT', '空壳输出不能覆盖旧成品')
        self.assertEqual(list(self.dir.glob('.*mc-tmp*')), [])
        self.conv.history.add_record.assert_not_called()

    def test_missing_output_with_rc0_preserves_existing_output(self):
        """F-001：rc==0 但未生成临时输出必须失败，不能覆盖旧成品或写历史。"""
        src = self._make('in.mp4', b'source')
        out = self._make('out.mp4', b'OLD-CONTENT')
        captured = []
        logs = []
        self.conv.set_callbacks(on_log=lambda lvl, msg: logs.append((lvl, msg)))
        proc = _FakeProc(returncode=0, lines=[])

        with patch('core.converter.subprocess.Popen',
                   side_effect=self._popen_factory(lambda cmd: proc, captured)), \
                patch.object(self.conv, 'get_duration', return_value=10.0):
            result = self.conv.convert(str(src), str(out), ConvertOptions())
        self.assertFalse(result)
        self.assertEqual(out.read_bytes(), b'OLD-CONTENT', '无输出不能破坏旧成品')
        self.assertEqual(list(self.dir.glob('.*mc-tmp*')), [])
        self.conv.history.add_record.assert_not_called()
        self.assertTrue(any(lvl == 'error' and '转换失败' in msg for lvl, msg in logs))

    def test_cancelled_conversion_preserves_existing_output(self):
        src = self._make('in.mp4', b'source')
        out = self._make('out.mp4', b'OLD-CONTENT')
        captured = []

        def make_proc(cmd):
            proc = _FakeProc(returncode=-9, lines=['frame=1 time=00:00:01.00\n'])

            def on_wait():
                Path(cmd[-1]).write_bytes(b'PARTIAL')
                self.conv._cancel_event.set()
                return -9

            proc._on_wait = on_wait
            return proc

        with patch('core.converter.subprocess.Popen', side_effect=self._popen_factory(make_proc, captured)), \
                patch.object(self.conv, 'get_duration', return_value=10.0):
            result = self.conv.convert(str(src), str(out), ConvertOptions())
        self.assertFalse(result)
        self.assertEqual(out.read_bytes(), b'OLD-CONTENT', '取消不能破坏旧输出')
        self.assertEqual(list(self.dir.glob('.*mc-tmp*')), [])

    def test_timeout_preserves_existing_output(self):
        src = self._make('in.mp4', b'source')
        out = self._make('out.mp4', b'OLD-CONTENT')
        captured = []
        proc = _FakeProc(returncode=1, poll_value=None)
        proc.wait = MagicMock(return_value=1)
        with patch('core.converter.subprocess.Popen', side_effect=self._popen_factory(lambda cmd: proc, captured)), \
                patch('core.converter.MediaConverter.get_duration', return_value=10.0), \
                patch('queue.Queue.get', side_effect=__import__('queue').Empty()), \
                patch('core.converter.time.monotonic', side_effect=[100.0, 100.0, 100.0, 5000.0]):
            result = self.conv.convert(str(src), str(out), ConvertOptions())
        self.assertFalse(result)
        self.assertEqual(out.read_bytes(), b'OLD-CONTENT')
        self.assertTrue(proc.kill_calls >= 1)
        self.assertEqual(list(self.dir.glob('.*mc-tmp*')), [])

    def test_stream_copy_success_promotes_temp(self):
        src = self._make('in.mp4', b'source')
        out = self._make('out.mkv', b'OLD')
        captured = []

        def make_proc(cmd):
            return _FakeProc(returncode=0, on_wait=lambda: Path(cmd[-1]).write_bytes(b'COPY-NEW'))

        with patch('core.converter.subprocess.Popen', side_effect=self._popen_factory(make_proc, captured)), \
                patch.object(self.conv, 'get_duration', return_value=10.0):
            result = self.conv.convert(str(src), str(out), ConvertOptions(stream_copy=True))
        self.assertTrue(result)
        self.assertEqual(out.read_bytes(), b'COPY-NEW')
        self.assertIn('copy', captured[0][0])

    def test_replace_audio_success_promotes_temp(self):
        src = self._make('in.mp4', b'source')
        audio = self._make('new.m4a', b'audio')
        out = self._make('out.mp4', b'OLD')
        captured = []

        def make_proc(cmd):
            return _FakeProc(returncode=0, on_wait=lambda: Path(cmd[-1]).write_bytes(b'NEW-AUDIO'))

        with patch('core.converter.subprocess.Popen', side_effect=self._popen_factory(make_proc, captured)), \
                patch.object(self.conv, 'get_duration', return_value=10.0):
            result = self.conv.convert(
                str(src), str(out),
                ConvertOptions(replace_audio_file=str(audio)))
        self.assertTrue(result)
        self.assertEqual(out.read_bytes(), b'NEW-AUDIO')
        self.assertEqual(captured[0][0].count('-i'), 2)

    def test_image_output_success_promotes_temp(self):
        src = self._make('in.mp4', b'source')
        out = self._make('out.jpg', b'OLD-JPG')
        captured = []

        def make_proc(cmd):
            return _FakeProc(returncode=0, on_wait=lambda: Path(cmd[-1]).write_bytes(b'NEW-JPG'))

        with patch('core.converter.subprocess.Popen', side_effect=self._popen_factory(make_proc, captured)), \
                patch.object(self.conv, 'get_duration', return_value=10.0):
            result = self.conv.convert(str(src), str(out), ConvertOptions())
        self.assertTrue(result)
        self.assertEqual(out.read_bytes(), b'NEW-JPG')

    def test_gpu_fallback_keeps_old_output_until_cpu_success(self):
        src = self._make('in.mp4', b'source')
        out = self._make('out.mp4', b'OLD')
        captured = []
        call_count = {'n': 0}

        def make_proc(cmd):
            call_count['n'] += 1
            if call_count['n'] == 1:
                return _FakeProc(returncode=1, lines=['Error: hardware decode failed\n'])
            return _FakeProc(returncode=0, on_wait=lambda: Path(cmd[-1]).write_bytes(b'CPU-NEW'))

        self.conv._ffmpeg_mgr.gpu_type = 'nvidia'
        self.conv._ffmpeg_mgr._hwaccel = 'cuda'
        self.conv._ffmpeg_mgr._gpu_status = GPUStatus(
            hardware_type='nvidia', encoder='h264_nvenc', hwaccel='cuda',
            usable=True, reason=GPU_OK)
        with patch('core.converter.subprocess.Popen', side_effect=self._popen_factory(make_proc, captured)), \
                patch.object(self.conv, 'get_duration', return_value=10.0):
            result = self.conv.convert(str(src), str(out), ConvertOptions(use_gpu=True))
        self.assertTrue(result, 'GPU 失败后 CPU 重试成功应返回 True')
        self.assertEqual(out.read_bytes(), b'CPU-NEW')
        self.assertIn('-hwaccel', captured[0][0])
        self.assertNotIn('-hwaccel', captured[1][0])
        self.assertEqual(list(self.dir.glob('.*mc-tmp*')), [])

    def test_run_command_segment_failure_preserves_old_segments(self):
        src = self._make('in.mp4', b'source')
        old0 = self._make('out_part_000.mp4', b'OLD0')
        old1 = self._make('out_part_001.mp4', b'OLD1')
        pattern = str(self.dir / 'out_part_%03d.mp4')
        cmd = ['/fake/ffmpeg', '-y', '-i', str(src), '-f', 'segment', pattern]
        captured = []
        proc = _FakeProc(returncode=1, lines=['Error: disk full\n'])
        with patch('core.converter.subprocess.Popen', side_effect=self._popen_factory(lambda c: proc, captured)), \
                patch.object(self.conv, 'get_duration', return_value=10.0):
            result = self.conv.run_command(
                cmd, str(src), str(self.dir / 'out_part_000.mp4'))
        self.assertFalse(result)
        self.assertEqual(old0.read_bytes(), b'OLD0')
        self.assertEqual(old1.read_bytes(), b'OLD1')
        self.assertIn('.mc-tmp-', captured[0][0][-1])
        self.assertEqual(list(self.dir.glob('.*mc-tmp*')), [])

    def test_run_command_segment_success_promotes_segments(self):
        src = self._make('in.mp4', b'source')
        old0 = self._make('out_part_000.mp4', b'OLD0')
        old1 = self._make('out_part_001.mp4', b'OLD1')
        pattern = str(self.dir / 'out_part_%03d.mp4')
        cmd = ['/fake/ffmpeg', '-y', '-i', str(src), '-f', 'segment', pattern]
        captured = []

        def make_proc(c):
            tmp_pattern = c[-1]

            def on_wait():
                Path(tmp_pattern.replace('%03d', '000')).write_bytes(b'NEW0')
                Path(tmp_pattern.replace('%03d', '001')).write_bytes(b'NEW1')

            return _FakeProc(returncode=0, on_wait=on_wait)

        with patch('core.converter.subprocess.Popen', side_effect=self._popen_factory(make_proc, captured)), \
                patch.object(self.conv, 'get_duration', return_value=10.0):
            result = self.conv.run_command(
                cmd, str(src), str(self.dir / 'out_part_000.mp4'))
        self.assertTrue(result)
        self.assertEqual(old0.read_bytes(), b'NEW0')
        self.assertEqual(old1.read_bytes(), b'NEW1')
        self.assertEqual(list(self.dir.glob('.*mc-tmp*')), [])

    def test_run_command_segments_out_lists_only_renamed_files(self):
        """F-004：只报告本次真正改名的分段，上次多出的旧分段不混入也不删除。"""
        src = self._make('in.mp4', b'source')
        old0 = self._make('out_part_000.mp4', b'OLD0')
        old1 = self._make('out_part_001.mp4', b'OLD1')
        pattern = str(self.dir / 'out_part_%03d.mp4')
        cmd = ['/fake/ffmpeg', '-y', '-i', str(src), '-f', 'segment', pattern]
        captured = []

        def make_proc(c):
            tmp_pattern = c[-1]

            def on_wait():
                Path(tmp_pattern.replace('%03d', '000')).write_bytes(b'NEW0')

            return _FakeProc(returncode=0, on_wait=on_wait)

        segments_out = ['stale.mp4']
        with patch('core.converter.subprocess.Popen', side_effect=self._popen_factory(make_proc, captured)), \
                patch.object(self.conv, 'get_duration', return_value=10.0):
            result = self.conv.run_command(
                cmd, str(src), str(self.dir / 'out_part_000.mp4'),
                segments_out=segments_out)
        self.assertTrue(result)
        self.assertEqual(segments_out, [str(self.dir / 'out_part_000.mp4')])
        self.assertEqual(old0.read_bytes(), b'NEW0')
        self.assertEqual(old1.read_bytes(), b'OLD1', '旧分段是用户既有文件，不得被清理')

    def test_run_command_segment_failure_leaves_segments_out_empty(self):
        src = self._make('in.mp4', b'source')
        old0 = self._make('out_part_000.mp4', b'OLD0')
        pattern = str(self.dir / 'out_part_%03d.mp4')
        cmd = ['/fake/ffmpeg', '-y', '-i', str(src), '-f', 'segment', pattern]
        captured = []
        proc = _FakeProc(returncode=1, lines=['Error: disk full\n'])
        segments_out = ['stale.mp4']
        with patch('core.converter.subprocess.Popen', side_effect=self._popen_factory(lambda c: proc, captured)), \
                patch.object(self.conv, 'get_duration', return_value=10.0):
            result = self.conv.run_command(
                cmd, str(src), str(self.dir / 'out_part_000.mp4'),
                segments_out=segments_out)
        self.assertFalse(result)
        self.assertEqual(segments_out, [])
        self.assertEqual(old0.read_bytes(), b'OLD0')

    def test_run_command_segment_getsize_failure_leaves_segments_out_empty(self):
        """批次 4：分段改名成功后 getsize 失败仍属失败，segments_out 必须保持为空。"""
        src = self._make('in.mp4', b'source')
        old0 = self._make('out_part_000.mp4', b'OLD0')
        pattern = str(self.dir / 'out_part_%03d.mp4')
        cmd = ['/fake/ffmpeg', '-y', '-i', str(src), '-f', 'segment', pattern]
        captured = []

        def make_proc(c):
            tmp_pattern = c[-1]

            def on_wait():
                Path(tmp_pattern.replace('%03d', '000')).write_bytes(b'NEW0')

            return _FakeProc(returncode=0, on_wait=on_wait)

        segments_out = ['stale.mp4']
        with patch('core.converter.subprocess.Popen',
                   side_effect=self._popen_factory(make_proc, captured)), \
                patch.object(self.conv, 'get_duration', return_value=10.0), \
                patch('core.converter.os.path.getsize',
                      side_effect=OSError('denied')):
            result = self.conv.run_command(
                cmd, str(src), str(self.dir / 'out_part_000.mp4'),
                segments_out=segments_out)
        self.assertFalse(result)
        self.assertEqual(segments_out, [])
        self.assertEqual(old0.read_bytes(), b'NEW0')

    def test_split_segments_failure_preserves_old_and_success_promotes(self):
        src = self._make('in.mp4', b'source')
        out_dir = self.dir / 'parts'
        out_dir.mkdir()
        old = out_dir / 'part_000.mp4'
        old.write_bytes(b'OLD')
        captured = []
        proc = _FakeProc(returncode=1, lines=['Error: boom\n'])
        with patch('core.converter.subprocess.Popen', side_effect=self._popen_factory(lambda c: proc, captured)), \
                patch.object(self.conv, 'get_duration', return_value=10.0):
            self.assertEqual(self.conv.split_segments(str(src), str(out_dir), 2), [])
        self.assertEqual(old.read_bytes(), b'OLD')
        self.assertEqual(list(out_dir.glob('.*mc-tmp*')), [])

        def make_proc(c):
            tmp_pattern = c[-1]

            def on_wait():
                Path(tmp_pattern.replace('%03d', '000')).write_bytes(b'NEW')

            return _FakeProc(returncode=0, on_wait=on_wait)

        with patch('core.converter.subprocess.Popen', side_effect=self._popen_factory(make_proc, captured)), \
                patch.object(self.conv, 'get_duration', return_value=10.0):
            files = self.conv.split_segments(str(src), str(out_dir), 2)
        self.assertEqual([Path(f).name for f in files], ['part_000.mp4'])
        self.assertEqual(old.read_bytes(), b'NEW')
        self.assertEqual(list(out_dir.glob('.*mc-tmp*')), [])

    def test_extract_subtitles_preserves_old_and_promotes(self):
        src = self._make('in.mkv', b'source')
        target = self._make('out.srt', b'OLD-SUB')
        captured = []
        proc = _FakeProc(returncode=1, lines=['Error: no subtitle\n'])
        with patch('core.converter.subprocess.Popen', side_effect=self._popen_factory(lambda c: proc, captured)):
            self.assertFalse(self.conv.extract_subtitles(str(src), 0, str(target)))
        self.assertEqual(target.read_bytes(), b'OLD-SUB')
        self.assertEqual(list(self.dir.glob('.*mc-tmp*')), [])

        def make_proc(c):
            return _FakeProc(returncode=0, on_wait=lambda: Path(c[-1]).write_bytes(b'NEW-SUB'))

        with patch('core.converter.subprocess.Popen', side_effect=self._popen_factory(make_proc, captured)):
            self.assertTrue(self.conv.extract_subtitles(str(src), 0, str(target)))
        self.assertEqual(target.read_bytes(), b'NEW-SUB')
        self.assertEqual(list(self.dir.glob('.*mc-tmp*')), [])

    def test_replace_failure_preserves_old_output(self):
        """os.replace 失败（如目标被占用）不能把旧文件毁掉，也不能报成功"""
        src = self._make('in.mp4', b'source')
        out = self._make('out.mp4', b'OLD')
        captured = []

        def make_proc(cmd):
            return _FakeProc(returncode=0, on_wait=lambda: Path(cmd[-1]).write_bytes(b'NEW'))

        with patch('core.converter.subprocess.Popen', side_effect=self._popen_factory(make_proc, captured)), \
                patch.object(self.conv, 'get_duration', return_value=10.0), \
                patch('core.converter.os.replace', side_effect=PermissionError('locked')):
            result = self.conv.convert(str(src), str(out), ConvertOptions())
        self.assertFalse(result)
        self.assertEqual(out.read_bytes(), b'OLD')
        self.assertEqual(list(self.dir.glob('.*mc-tmp*')), [])


# ──────────────────────────────────────────────────────────────────────
# P1 #6 / P2 #10：validate_extra_args
# ──────────────────────────────────────────────────────────────────────


class TestExtraArgsValidation(unittest.TestCase):

    def test_dangling_flag_dropped_when_value_unsafe(self):
        self.assertEqual(validate_extra_args(['-map_metadata', 'a=b']), [])
        self.assertEqual(validate_extra_args(['-pix_fmt', 'yuv420p;rm -rf /']), [])

    def test_dangling_flag_at_end_dropped(self):
        self.assertEqual(validate_extra_args(['-map_metadata']), [])
        self.assertEqual(validate_extra_args(['-threads', '4', '-pix_fmt']), ['-threads', '4'])

    def test_flag_followed_by_another_flag_dropped(self):
        self.assertEqual(validate_extra_args(['-pix_fmt', '-threads', '4']), ['-threads', '4'])

    def test_non_string_elements_skipped(self):
        self.assertEqual(
            validate_extra_args(['-pix_fmt', 123, None, '-threads', '4']),
            ['-threads', '4'])
        self.assertEqual(validate_extra_args('-an'), [])

    def test_bool_flags_still_work(self):
        self.assertEqual(validate_extra_args(['-an', 'foo', '-sn']), ['-an', '-sn'])


# ──────────────────────────────────────────────────────────────────────
# P1 #7 / P2 #17：进度解析白名单与超长小数
# ──────────────────────────────────────────────────────────────────────


class TestProgressHardening(unittest.TestCase):

    def setUp(self):
        self.parser = ProgressParser()

    def test_overlong_fraction_truncated_not_multiplied(self):
        self.assertEqual(
            self.parser.parse_progress('time=00:00:01.1234567890', 10.0), 11)
        self.assertEqual(
            self.parser.parse_progress('time=00:00:30.9999999', 60.0), 51)

    def test_huge_fraction_does_not_raise(self):
        line = 'time=00:00:01.' + '1' * 5000
        self.assertEqual(self.parser.parse_progress(line, 10.0), 11)

    def test_time_whitelist_rejects_scientific_and_non_finite(self):
        for text in ('1e5', 'nan', 'inf', '-inf', '-5', 'abc', '1:2:3:4', ''):
            self.assertEqual(self.parser.parse_time_to_seconds(text), 0.0, text)
        self.assertAlmostEqual(self.parser.parse_time_to_seconds('30.5'), 30.5)
        self.assertAlmostEqual(
            self.parser.parse_time_to_seconds('00:00:30.123456789'), 30.123456)
        self.assertEqual(self.parser.parse_time_to_seconds('1:30'), 90.0)

    def test_non_finite_total_duration_rejected(self):
        self.assertIsNone(self.parser.parse_progress('time=00:00:01.0', float('nan')))
        self.assertIsNone(self.parser.parse_progress('time=00:00:01.0', float('inf')))
        self.assertIsNone(self.parser.compute_eta(
            'time=00:00:01.0 speed=2.0x', float('nan')))


# ──────────────────────────────────────────────────────────────────────
# P1 #8：绝对运行时间上限
# ──────────────────────────────────────────────────────────────────────


class TestAbsoluteTimeoutCap(_TempCase):

    def test_initial_timeout_linear_but_runtime_capped_absolutely(self):
        # 初始窗口保持 duration*10+120 的线性放宽（历史约定，2h 视频=72120s），
        # 绝对上限由 _run_ffmpeg 的 absolute_deadline（_MAX_TOTAL_TIMEOUT）兜底。
        self.assertEqual(converter_mod._initial_timeout(10 ** 9), 10 ** 10 + 120)
        self.assertEqual(converter_mod._initial_timeout(0), 3600)
        self.assertEqual(converter_mod._initial_timeout(60), 720)

    def test_huge_initial_timeout_is_clamped_by_absolute_cap(self):
        """即使初始窗口线性放大到远超 12h，实际运行仍会在绝对上限处中止。"""
        src = self._make('in.mp4', b'source')
        out = self.dir / 'out.mp4'
        proc = _FakeProc(returncode=1, lines=[], poll_value=None)
        proc.wait = MagicMock(return_value=1)
        logs = []
        self.conv.set_callbacks(on_log=lambda lvl, msg: logs.append((lvl, msg)))

        with patch('core.converter.subprocess.Popen', return_value=proc), \
                patch.object(self.conv, 'get_duration', return_value=10 ** 6), \
                patch.object(converter_mod, '_MAX_TOTAL_TIMEOUT', 10.0), \
                patch('queue.Queue.get', side_effect=[__import__('queue').Empty()]), \
                patch('core.converter.time.monotonic', side_effect=[0.0, 11.0]):
            result = self.conv._run_ffmpeg(
                ['/fake/ffmpeg', '-y', '-i', str(src), str(out)],
                str(src), str(out), '.mp4', ConvertOptions())
        self.assertFalse(result)
        self.assertTrue(any('最长运行时间上限' in msg for _, msg in logs))
        self.assertGreaterEqual(proc.kill_calls, 1)

    def test_progress_cannot_extend_past_absolute_cap(self):
        src = self._make('in.mp4', b'source')
        out = self.dir / 'out.mp4'
        captured = []
        proc = _FakeProc(returncode=1, lines=[], poll_value=None)
        proc.wait = MagicMock(return_value=1)
        logs = []
        self.conv.set_callbacks(on_log=lambda lvl, msg: logs.append((lvl, msg)))

        def fake_popen(cmd, **kwargs):
            captured.append(list(cmd))
            return proc

        with patch('core.converter.subprocess.Popen', side_effect=fake_popen), \
                patch.object(self.conv, 'get_duration', return_value=60.0), \
                patch.object(converter_mod, '_MAX_TOTAL_TIMEOUT', 10.0), \
                patch('queue.Queue.get', side_effect=[('frame=1 time=00:00:01.00\n'), __import__('queue').Empty()]), \
                patch('core.converter.time.monotonic', side_effect=[0.0, 1.0, 11.0]):
            result = self.conv._run_ffmpeg(
                ['/fake/ffmpeg', '-y', '-i', str(src), str(out)],
                str(src), str(out), '.mp4', ConvertOptions())
        self.assertFalse(result)
        self.assertTrue(any('最长运行时间上限' in msg for _, msg in logs))
        self.assertTrue(proc.kill_calls >= 1)


# ──────────────────────────────────────────────────────────────────────
# P1 #9 / P1 #10 / P2 #1-#5：子进程 stdin / 登记 / 收尸 / 错误行有界
# ──────────────────────────────────────────────────────────────────────


class TestSubprocessHardening(_TempCase):

    def test_ffmpeg_popen_uses_devnull_stdin(self):
        src = self._make('in.mp4', b'source')
        out = self.dir / 'out.mp4'
        captured = {}

        def fake_popen(cmd, **kwargs):
            captured.update(kwargs)
            return _FakeProc(returncode=0, on_wait=lambda: Path(cmd[-1]).write_bytes(b'NEW'))

        with patch('core.converter.subprocess.Popen', side_effect=fake_popen), \
                patch.object(self.conv, 'get_duration', return_value=10.0):
            self.assertTrue(self.conv.convert(str(src), str(out), ConvertOptions()))
        self.assertIs(captured.get('stdin'), subprocess.DEVNULL)

    def test_probe_run_capture_uses_devnull_stdin_and_registers(self):
        starts, ends = [], []
        probe = MediaProbe(MagicMock(), process_start=starts.append, process_end=ends.append)
        proc = _FakeProc(returncode=0)
        captured = {}

        def fake_popen(cmd, **kwargs):
            captured.update(kwargs)
            return proc

        with patch('subprocess.Popen', side_effect=fake_popen):
            code, _out, _err = probe._run_capture(['ffprobe', '-version'], 5)
        self.assertEqual(code, 0)
        self.assertIs(captured.get('stdin'), subprocess.DEVNULL)
        self.assertEqual(starts, [proc])
        self.assertEqual(ends, [proc])
        self.assertEqual(probe._active_processes, set())

    def test_probe_run_capture_process_start_failure_kills_and_unregisters(self):
        probe = MediaProbe(MagicMock(), process_start=MagicMock(side_effect=RuntimeError('boom')))
        proc = _FakeProc(returncode=0, poll_value=None)
        with patch('subprocess.Popen', return_value=proc):
            with self.assertRaises(RuntimeError):
                probe._run_capture(['ffprobe'], 5)
        self.assertTrue(proc.kill_calls >= 1, '登记失败也必须终止子进程，不能泄漏')
        self.assertTrue(proc.wait_calls, 'kill 后必须 wait 收尸')
        self.assertEqual(probe._active_processes, set())

    def test_probe_run_capture_timeout_kills_reaps_and_closes_pipes(self):
        probe = MediaProbe(MagicMock(), process_start=MagicMock(), process_end=MagicMock())
        proc = MagicMock()
        proc.communicate.side_effect = subprocess.TimeoutExpired('x', 1)
        proc.returncode = None
        proc.poll.return_value = None
        with patch('subprocess.Popen', return_value=proc):
            probe._run_capture(['ffprobe'], 1)
        self.assertTrue(proc.kill.called)
        self.assertTrue(proc.wait.called, '超时 kill 后必须 wait')
        self.assertTrue(proc.stdout.close.called or proc.stderr.close.called)

    def test_probe_cancel_active_waits_after_kill(self):
        probe = MediaProbe(MagicMock())
        proc = MagicMock()
        proc.wait.return_value = 0
        probe._active_processes.add(proc)
        probe.cancel_active()
        proc.kill.assert_called_once()
        proc.wait.assert_called_once_with(timeout=1)

    def test_probe_raw_and_duration_go_through_registered_capture(self):
        mgr = MagicMock()
        mgr.ffprobe_path = '/fake/ffprobe'
        probe = MediaProbe(mgr)
        with patch.object(probe, '_run_capture', return_value=(1, '', 'boom')) as capture:
            self.assertEqual(probe.get_info('missing.mp4'), {})
            self.assertEqual(probe.get_duration('missing2.mp4'), 0.0)
        self.assertGreaterEqual(capture.call_count, 2)

    def test_probe_cancel_active_reaps_or_does_not_hang(self):
        probe = MediaProbe(MagicMock())
        proc = MagicMock()
        proc.communicate.side_effect = [
            subprocess.TimeoutExpired('x', 1), ('', '')]
        proc.returncode = 0
        proc.poll.return_value = 0
        with patch('subprocess.Popen', return_value=proc):
            code, _out, _err = probe._run_capture(['ffprobe'], 1)
        self.assertEqual(code, 0)
        proc.kill.assert_called_once()
        self.assertTrue(proc.wait.called)

    def test_error_lines_bounded(self):
        src = self._make('in.mp4', b'source')
        out = self.dir / 'out.mp4'
        lines = [f'Error: bad frame {i}\n' for i in range(500)]
        proc = _FakeProc(returncode=1, lines=lines)
        captured = {}

        def fake_popen(cmd, **kwargs):
            captured['cmd'] = list(cmd)
            return proc

        failure = {}
        with patch('core.converter.subprocess.Popen', side_effect=fake_popen), \
                patch.object(self.conv, 'get_duration', return_value=10.0):
            self.conv._run_ffmpeg(
                ['/fake/ffmpeg', '-y', '-i', str(src), str(out)],
                str(src), str(out), '.mp4', ConvertOptions(), failure_sink=failure,
                add_to_history=False)
        self.assertLessEqual(len(failure.get('lines', [])), 160)
        self.assertLess(len(failure.get('lines', [])), 500)

    def test_run_ffmpeg_finally_waits_for_killed_process(self):
        src = self._make('in.mp4', b'source')
        out = self.dir / 'out.mp4'
        proc = _FakeProc(returncode=None, lines=[], poll_value=None)
        proc.wait = MagicMock(return_value=None)
        with patch('core.converter.subprocess.Popen', return_value=proc), \
                patch.object(self.conv, 'get_duration', return_value=10.0):
            result = self.conv._run_ffmpeg(
                ['/fake/ffmpeg', '-y', '-i', str(src), str(out)],
                str(src), str(out), '.mp4', ConvertOptions(), add_to_history=False)
        # rc 从 wait 取不到 → P2 #9 一律失败
        self.assertFalse(result)
        self.assertTrue(proc.terminate_calls >= 1)
        self.assertTrue(proc.wait.called, 'finally 必须 wait 收尸')

    def test_split_segments_timeout_reaps_and_closes(self):
        src = self._make('in.mp4', b'source')
        out_dir = self.dir / 'parts'
        proc = MagicMock()
        proc.communicate.side_effect = subprocess.TimeoutExpired('x', 1)
        proc.poll.return_value = None
        with patch('core.converter.subprocess.Popen', return_value=proc), \
                patch.object(self.conv, 'get_duration', return_value=10.0):
            self.assertEqual(self.conv.split_segments(str(src), str(out_dir), 2), [])
        proc.kill.assert_called_once()
        self.assertTrue(proc.wait.called)

    def test_extract_subtitles_timeout_reaps_and_closes(self):
        src = self._make('in.mkv', b'source')
        target = self.dir / 'out.srt'
        proc = MagicMock()
        proc.communicate.side_effect = subprocess.TimeoutExpired('x', 1)
        proc.poll.return_value = None
        with patch('core.converter.subprocess.Popen', return_value=proc):
            self.assertFalse(self.conv.extract_subtitles(str(src), 0, str(target)))
        proc.kill.assert_called_once()
        self.assertTrue(proc.wait.called)


# ──────────────────────────────────────────────────────────────────────
# P2 #7 / P2 #16：回调读取安全 + 异常隔离 + 日志清洗
# ──────────────────────────────────────────────────────────────────────


class TestCallbacksAndSanitizing(_TempCase):

    def test_callback_exceptions_isolated_from_conversion(self):
        src = self._make('in.mp4', b'source')
        out = self.dir / 'out.mp4'

        def boom(*_args, **_kwargs):
            raise RuntimeError('ui callback exploded')

        self.conv.set_callbacks(on_log=boom, on_progress=boom,
                                on_progress_pct=boom, on_eta=boom)
        # 临时输出路径在 Popen 时才知道：用闭包改写
        captured = {}

        def fake_popen(cmd, **kwargs):
            captured['cmd'] = list(cmd)
            return _FakeProc(
                returncode=0,
                lines=['frame=10 time=00:00:05.00 speed=1.0x\n'],
                on_wait=lambda: Path(cmd[-1]).write_bytes(b'NEW'))

        with patch('core.converter.subprocess.Popen', side_effect=fake_popen), \
                patch.object(self.conv, 'get_duration', return_value=10.0):
            result = self.conv.convert(str(src), str(out), ConvertOptions())
        self.assertTrue(result, 'UI 回调抛异常不能把成功转换变成失败')

    def test_progress_and_log_lines_sanitized(self):
        src = self._make('in.mp4', b'source')
        out = self.dir / 'out.mp4'
        progress, logs = [], []
        self.conv.set_callbacks(
            on_log=lambda lvl, msg: logs.append((lvl, msg)),
            on_progress=lambda msg: progress.append(msg))
        proc = _FakeProc(
            returncode=1,
            lines=['frame=1 time=00:00:01.00 \x1b[31mred\x07\n',
                   'Error: bad \x1b[2Jline\x00\n'])
        with patch('core.converter.subprocess.Popen', return_value=proc), \
                patch.object(self.conv, 'get_duration', return_value=10.0):
            self.conv._run_ffmpeg(
                ['/fake/ffmpeg', '-y', '-i', str(src), str(out)],
                str(src), str(out), '.mp4', ConvertOptions(), add_to_history=False)
        self.assertTrue(progress)
        for text in progress + [msg for _, msg in logs]:
            self.assertNotIn('\x1b', text)
            self.assertNotIn('\x07', text)
            self.assertNotIn('\x00', text)
        self.assertTrue(any('red' in text for text in progress))

    def test_sanitize_helper_folds_newlines(self):
        text = _sanitize_log_text('line1\nline2\rline3\x1b[31m')
        self.assertNotIn('\n', text)
        self.assertNotIn('\r', text)
        self.assertNotIn('\x1b', text)
        self.assertIn('line1', text)
        self.assertIn('line2', text)

    def test_failure_log_does_not_inject_newline_from_path(self):
        src = self._make('in.mp4', b'source')
        out = self.dir / 'evil\nFAKE-LINE.mp4'
        logs = []
        self.conv.set_callbacks(on_log=lambda lvl, msg: logs.append(msg))
        proc = _FakeProc(returncode=1, lines=['Error: bad\n'])
        with self.assertLogs('MediaConverter', level='ERROR') as captured:
            with patch('core.converter.subprocess.Popen', return_value=proc), \
                    patch.object(self.conv, 'get_duration', return_value=10.0):
                self.conv._run_ffmpeg(
                    ['/fake/ffmpeg', '-y', '-i', str(src), str(out)],
                    str(src), str(out), '.mp4', ConvertOptions(), add_to_history=False)
        for msg in logs:
            self.assertNotIn('\n', msg, f'回调消息不应含换行: {msg!r}')
        logged = '\n'.join(captured.output)
        self.assertNotIn('evil\nFAKE-LINE', logged, '文件名里的换行不能伪造日志行')
        self.assertIn('evil FAKE-LINE.mp4', logged)


# ──────────────────────────────────────────────────────────────────────
# P2 #9：returncode None 一律失败
# ──────────────────────────────────────────────────────────────────────


class TestReturncodeNoneFailure(_TempCase):

    def test_returncode_none_is_failure_even_if_temp_written(self):
        src = self._make('in.mp4', b'source')
        out = self._make('out.mp4', b'OLD')
        logs = []
        self.conv.set_callbacks(on_log=lambda lvl, msg: logs.append((lvl, msg)))
        proc = _FakeProc(returncode=0, lines=['frame=1 time=00:00:01.00\n'])

        def fake_popen(cmd, **kwargs):
            Path(cmd[-1]).write_bytes(b'TRUNCATED')
            proc.returncode = None
            proc._poll_value = None
            proc.wait = MagicMock(return_value=None)
            return proc

        with patch('core.converter.subprocess.Popen', side_effect=fake_popen), \
                patch.object(self.conv, 'get_duration', return_value=10.0):
            result = self.conv._run_ffmpeg(
                ['/fake/ffmpeg', '-y', '-i', str(src), str(out)],
                str(src), str(out), '.mp4', ConvertOptions())
        self.assertFalse(result, 'returncode=None 一律失败')
        self.assertEqual(out.read_bytes(), b'OLD', '失败不能破坏旧输出')
        self.conv.history.add_record.assert_not_called()
        self.assertTrue(any('返回码: 未知' in msg for _, msg in logs))
        self.assertEqual(list(self.dir.glob('.*mc-tmp*')), [])


# ──────────────────────────────────────────────────────────────────────
# P2 #15：extra_args 放在 -map_metadata 0 之后
# ──────────────────────────────────────────────────────────────────────


class TestExtraArgsPlacement(_TempCase):

    def _cmd(self, out_name, opts):
        src = self._make('in.mp4')
        return self.conv.build_command(str(src), str(self.dir / out_name), opts)

    def test_extra_args_after_map_metadata_for_video(self):
        opts = ConvertOptions(extra_args=['-map_metadata', '7', '-map_chapters', '0'])
        cmd = self._cmd('out.mp4', opts)
        self.assertIsNotNone(cmd)
        self.assertEqual(cmd[-3:], ['-map_chapters', '0', cmd[-1]])
        positions = [i for i, token in enumerate(cmd) if token == '-map_metadata']
        self.assertEqual(len(positions), 2)
        self.assertEqual(cmd[positions[0] + 1], '0')
        self.assertEqual(cmd[positions[1] + 1], '7', '用户 extra_args 必须在 -map_metadata 0 之后生效')
        self.assertGreater(positions[1], positions[0])

    def test_extra_args_not_duplicated_for_video_and_gif(self):
        for name in ('out.mp4', 'out.gif'):
            opts = ConvertOptions(extra_args=['-movflags', '+faststart'])
            cmd = self._cmd(name, opts)
            self.assertEqual(cmd.count('-movflags'), 1, name)
            self.assertGreater(cmd.index('-movflags'), cmd.index('-map_metadata'))

    def test_audio_output_extra_args_after_map_metadata(self):
        opts = ConvertOptions(extra_args=['-movflags', '+faststart'])
        cmd = self._cmd('out.mp3', opts)
        self.assertIsNotNone(cmd)
        self.assertGreater(cmd.index('-movflags'), cmd.index('-map_metadata'))
        self.assertEqual(cmd.count('-movflags'), 1)

    def test_stream_copy_extra_args_before_output(self):
        opts = ConvertOptions(stream_copy=True,
                              extra_args=['-map_metadata', '9'])
        cmd = self._cmd('out.mkv', opts)
        self.assertIsNotNone(cmd)
        positions = [i for i, token in enumerate(cmd) if token == '-map_metadata']
        self.assertEqual(len(positions), 2)
        self.assertEqual(cmd[positions[-1] + 1], '9')
        self.assertEqual(cmd[-1], str(self.dir / 'out.mkv'))

    def test_replace_audio_extra_args_after_map_metadata(self):
        audio = self._make('new.m4a')
        opts = ConvertOptions(replace_audio_file=str(audio),
                              extra_args=['-map_metadata', '5'])
        cmd = self._cmd('out.mp4', opts)
        positions = [i for i, token in enumerate(cmd) if token == '-map_metadata']
        self.assertEqual(len(positions), 2)
        self.assertEqual(cmd[positions[-1] + 1], '5')
        self.assertEqual(cmd[-1], str(self.dir / 'out.mp4'))

    def test_image_to_video_extra_args_after_map_metadata(self):
        src = self._make('in.jpg')
        opts = ConvertOptions(extra_args=['-map_metadata', '5'])
        cmd = self.conv.build_command(str(src), str(self.dir / 'out.mp4'), opts)
        positions = [i for i, token in enumerate(cmd) if token == '-map_metadata']
        self.assertEqual(len(positions), 2)
        self.assertEqual(cmd[positions[-1] + 1], '5')
        self.assertEqual(cmd[-1], str(self.dir / 'out.mp4'))


# ──────────────────────────────────────────────────────────────────────
# P2 #18 / #19 / #21 / #22 / #26：probe / ffmpeg 健壮性
# ──────────────────────────────────────────────────────────────────────


class TestProbeAndFfmpegHardening(unittest.TestCase):

    def setUp(self):
        self.mgr = MagicMock()
        self.mgr.ffmpeg_path = '/fake/ffmpeg'
        self.mgr.ffprobe_path = '/fake/ffprobe'
        self.probe = MediaProbe(self.mgr)

    def test_estimate_output_size_finite_guards(self):
        opts = ConvertOptions()
        opts.quality = -10 ** 9
        with patch.object(self.probe, 'get_info', return_value={
                'duration': '60', 'size': str(10 * 1024 * 1024)}):
            result = self.probe.estimate_output_size('in.mp4', opts)
        self.assertIsNotNone(result)
        self.assertTrue(math.isfinite(result))

        opts.quality = float('nan')
        with patch.object(self.probe, 'get_info', return_value={
                'duration': '60', 'size': '1000000'}):
            self.assertIsNone(self.probe.estimate_output_size('in.mp4', opts))

        with patch.object(self.probe, 'get_info', return_value={'duration': 'nan'}):
            self.assertIsNone(self.probe.estimate_output_size(
                'in.mp4', ConvertOptions(bitrate='2M')))
        bad_bitrate = ConvertOptions()
        bad_bitrate.bitrate = '1e999'
        with patch.object(self.probe, 'get_info', return_value={'duration': '60'}):
            self.assertIsNone(self.probe.estimate_output_size('in.mp4', bad_bitrate))

    def test_flatten_info_tolerates_bad_shapes(self):
        self.assertEqual(self.probe._flatten_info([]), {})
        self.assertEqual(self.probe._flatten_info('nope'), {})
        self.assertEqual(self.probe._flatten_info({'streams': 'bad', 'format': 123}), {})
        self.assertEqual(self.probe._flatten_info({'streams': [None]}), {})
        self.assertEqual(self.probe._flatten_info({'streams': [], 'format': None}), {})

    def test_probe_raw_tolerates_bad_json_shape(self):
        with patch.object(self.probe, '_run_capture', return_value=(0, '[1, 2]', '')):
            self.assertEqual(self.probe.get_info('weird.mp4'), {})
        with patch.object(self.probe, '_run_capture', return_value=(0, '{bad', '')):
            self.assertEqual(self.probe.get_info('weird2.mp4'), {})

    def test_get_info_returns_copy_not_cache_object(self):
        with patch.object(self.probe, '_run_capture', return_value=(
                0, '{"streams":[{"width":1920}],"format":{"duration":"5"}}', '')):
            first = self.probe.get_info('copy.mp4')
            first['injected'] = 'x'
            second = self.probe.get_info('copy.mp4')
        self.assertNotIn('injected', second)
        self.assertEqual(second['width'], '1920')

    def test_failed_probe_negative_cache_and_ttl(self):
        with patch.object(self.probe, '_run_capture', return_value=(1, '', 'bad')) as capture, \
                patch('core.probe.time.monotonic', side_effect=[0.0, 10.0, 100.0, 100.0]):
            self.assertEqual(self.probe.get_info('bad.mp4'), {})
            self.assertEqual(self.probe.get_info('bad.mp4'), {})
            self.assertEqual(capture.call_count, 1, 'TTL 内坏文件不重复探测')
            self.assertEqual(self.probe.get_info('bad.mp4'), {})
            self.assertEqual(capture.call_count, 2, 'TTL 过期后重新探测')

    def test_no_negative_cache_when_ffprobe_not_ready(self):
        mgr = MagicMock()
        mgr.ffprobe_path = None
        probe = MediaProbe(mgr)
        self.assertEqual(probe.get_info('a.mp4'), {})
        self.assertEqual(probe.get_info('a.mp4'), {})
        self.assertEqual(len(probe._failed_cache), 0)
        mgr.ffprobe_path = '/fake/ffprobe'
        with patch.object(probe, '_run_capture', return_value=(
                0, '{"format":{"duration":"3"}}', '')) as capture:
            self.assertEqual(probe.get_info('a.mp4')['duration'], '3')
        self.assertEqual(capture.call_count, 1)

    def test_wmic_csv_with_comma_in_model(self):
        text = ('Node,DriverVersion,Name\n'
                'HOST,31.0.15.3623,"NVIDIA GeForce RTX 4060, OC"\n'
                'HOST,31.0.0.1,Microsoft Basic Display Adapter\n')
        adapters = _parse_wmic_csv(text)
        self.assertEqual(adapters, [('NVIDIA GeForce RTX 4060, OC', '31.0.15.3623')])

    def test_probe_wmi_adapters_uses_csv_fallback(self):
        mgr = FFmpegManager()
        wmic_csv = ('Node,DriverVersion,Name\n'
                    'HOST,31.0.15.3623,"NVIDIA GeForce RTX 4060, OC"\n')
        with patch('core.ffmpeg.pc.IS_WINDOWS', True), \
                patch.object(mgr, '_run_powershell', return_value=''), \
                patch.object(mgr, '_run_wmic', return_value=wmic_csv):
            adapters = mgr._probe_wmi_adapters()
        self.assertEqual(adapters, [('NVIDIA GeForce RTX 4060, OC', '31.0.15.3623')])

    def test_hash_mismatch_sets_warning_and_init_surfaces_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fake_ffmpeg = root / 'ffmpeg'
            fake_ffmpeg.write_bytes(b'original-binary')
            history = root / 'history'
            mgr = FFmpegManager()
            mgr.ffmpeg_path = str(fake_ffmpeg)
            with patch('core.ffmpeg.history_dir', return_value=history):
                mgr._verify_ffmpeg_hash()
                self.assertEqual(mgr.ffmpeg_hash_warning, '')
                fake_ffmpeg.write_bytes(b'tampered-binary-content')
                mgr._verify_ffmpeg_hash()
            self.assertIn('指纹', mgr.ffmpeg_hash_warning)
            self.assertIn('SHA256', mgr.ffmpeg_hash_warning)

            conv = MediaConverter()
            conv._ffmpeg_mgr = mgr
            logs = []
            conv.set_callbacks(on_log=lambda lvl, msg: logs.append((lvl, msg)))
            with patch.object(mgr, 'find_ffmpeg', return_value=str(fake_ffmpeg)), \
                    patch.object(mgr, 'get_version', return_value='9.1'), \
                    patch.object(mgr, 'detect_gpu', return_value=(None, None)):
                self.assertTrue(conv.init())
            warnings = [msg for lvl, msg in logs if lvl == 'warning']
            self.assertTrue(any('指纹' in msg for msg in warnings))

    def test_gpu_cache_lock_prevents_duplicate_detection(self):
        clear_gpu_cache()
        self.addCleanup(clear_gpu_cache)
        mgr = FFmpegManager()
        mgr.ffmpeg_path = '/fake/ffmpeg'
        started = threading.Event()
        release = threading.Event()
        calls = []

        def fake_detect():
            calls.append(1)
            started.set()
            release.wait(2.0)
            return GPUStatus(hardware_type='nvidia', encoder='h264_nvenc',
                             hwaccel='cuda', usable=True, reason=GPU_OK)

        results = []
        with patch.object(mgr, '_detect_gpu_status', side_effect=fake_detect):
            threads = [threading.Thread(target=lambda: results.append(mgr.detect_gpu()))
                       for _ in range(2)]
            for thread in threads:
                thread.start()
            started.wait(2.0)
            time.sleep(0.1)
            release.set()
            for thread in threads:
                thread.join(3.0)
        self.assertEqual(len(calls), 1, '并发 detect_gpu 只能实测一次')
        self.assertEqual(results, [('nvidia', 'cuda'), ('nvidia', 'cuda')])

    def test_gpu_warning_emitted_once_under_concurrency(self):
        conv = MediaConverter()
        conv._ffmpeg_mgr._gpu_status = GPUStatus(
            hardware_type='nvidia', reason='driver_too_old', usable=False,
            message='驱动过旧', advice='请更新驱动')
        logs = []
        conv.set_callbacks(on_log=lambda lvl, msg: logs.append((lvl, msg)))
        threads = [threading.Thread(target=conv._warn_gpu_unusable_once)
                   for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(3.0)
        self.assertEqual(len(logs), 2, 'GPU 警告只应发一次（1 行结论 + 1 行建议）')


# ──────────────────────────────────────────────────────────────────────
# P2 #24 / #25 / P2 GUI #7：并发输出 / 路径规范化 / cleanup 不 wait / 作用域取消
# ──────────────────────────────────────────────────────────────────────


class TestConcurrencyAndCleanup(_TempCase):

    def test_concurrent_convert_same_output_rejected(self):
        src = self._make('in.mp4', b'source')
        out = self.dir / 'out.mp4'
        started = threading.Event()
        release = threading.Event()
        calls = []

        def fake_run(cmd, input_file, output_file, output_ext, opts, *args, **kwargs):
            calls.append(output_file)
            started.set()
            release.wait(3.0)
            return True

        results = {}
        with patch.object(self.conv, '_run_ffmpeg', side_effect=lambda *a, **k: fake_run(*a, **k)):
            first = threading.Thread(target=lambda: results.setdefault(
                'first', self.conv.convert(str(src), str(out), ConvertOptions())))
            first.start()
            self.assertTrue(started.wait(3.0))
            second_result = self.conv.convert(str(src), str(out), ConvertOptions())
            release.set()
            first.join(3.0)
        self.assertFalse(second_result, '同一输出路径的并发任务必须被拒绝')
        self.assertTrue(results.get('first'))
        self.assertEqual(len(calls), 1)
        # 前一个任务结束后可再次使用该输出路径
        with patch.object(self.conv, '_run_ffmpeg', return_value=True):
            self.assertTrue(self.conv.convert(str(src), str(out), ConvertOptions()))

    def test_concurrent_run_command_same_output_rejected(self):
        src = self._make('in.mp4', b'source')
        out = self.dir / 'out.mp4'
        cmd = ['/fake/ffmpeg', '-y', '-i', str(src), str(out)]
        started = threading.Event()
        release = threading.Event()
        results = {}

        def fake_run(*args, **kwargs):
            started.set()
            release.wait(3.0)
            return True

        with patch.object(self.conv, '_run_ffmpeg', side_effect=fake_run):
            first = threading.Thread(target=lambda: results.setdefault(
                'first', self.conv.run_command(cmd, str(src), str(out))))
            first.start()
            self.assertTrue(started.wait(3.0))
            second = self.conv.run_command(cmd, str(src), str(out))
            release.set()
            first.join(3.0)
        self.assertFalse(second)
        self.assertTrue(results.get('first'))

    def test_cleanup_does_not_wait_and_increments_generation(self):
        before = self.conv._cancel_gen
        proc = MagicMock()
        proc.poll.return_value = None
        self.conv._active_processes.add(proc)
        self.conv.cleanup()
        self.assertTrue(self.conv._cancel_event.is_set())
        self.assertGreater(self.conv._cancel_gen, before)
        proc.terminate.assert_called_once()
        proc.kill.assert_called_once()
        proc.wait.assert_not_called()
        self.assertEqual(self.conv._active_processes, set())

    def test_cleanup_skips_finished_processes(self):
        proc = MagicMock()
        proc.poll.return_value = 0
        self.conv._active_processes.add(proc)
        self.conv.cleanup()
        proc.terminate.assert_not_called()
        proc.kill.assert_not_called()
        proc.wait.assert_not_called()

    def test_cancel_owner_only_affects_scope(self):
        owner_a, owner_b = object(), object()
        proc_a, proc_b = MagicMock(), MagicMock()
        proc_a.poll.return_value = None
        proc_b.poll.return_value = None
        self.conv.register_process(proc_a, owner=owner_a)
        self.conv.register_process(proc_b, owner=owner_b)
        gen_before = self.conv._cancel_gen

        self.conv.cancel_owner(owner_a)

        proc_a.terminate.assert_called_once()
        proc_a.kill.assert_called_once()
        proc_b.terminate.assert_not_called()
        proc_b.kill.assert_not_called()
        self.assertFalse(self.conv._cancel_event.is_set())
        self.assertEqual(self.conv._cancel_gen, gen_before)
        self.assertTrue(self.conv._cancellation_requested(gen_before, owner_a))
        self.assertFalse(self.conv._cancellation_requested(gen_before, owner_b))

        self.conv.release_owner(owner_a)
        self.assertFalse(self.conv._cancellation_requested(gen_before, owner_a))
        # 全局 cleanup 仍能终止未受作用域影响的进程
        self.conv.cleanup()
        proc_b.terminate.assert_called_once()

    def test_scoped_cancel_does_not_touch_unowned_processes(self):
        owner = object()
        unowned = MagicMock()
        unowned.poll.return_value = None
        owned = MagicMock()
        owned.poll.return_value = None
        self.conv.register_process(unowned)
        self.conv.register_process(owned, owner=owner)
        self.conv.cancel_owner(owner)
        owned.terminate.assert_called_once()
        unowned.terminate.assert_not_called()

    def test_convert_rejects_cancelled_owner_before_popen(self):
        src = self._make('in.mp4', b'source')
        out = self.dir / 'out.mp4'
        owner = object()
        self.conv.cancel_owner(owner)
        with patch('core.converter.subprocess.Popen') as popen:
            self.assertFalse(self.conv.convert(
                str(src), str(out), ConvertOptions(), owner=owner))
        popen.assert_not_called()


# ──────────────────────────────────────────────────────────────────────
# P2 core #6 / #7：队列
# ──────────────────────────────────────────────────────────────────────


class TestQueueHardening(unittest.TestCase):

    def setUp(self):
        self.converter = MagicMock()
        self.converter.ffmpeg_path = '/fake/ffmpeg'
        self.converter.convert.return_value = True

    def test_task_ids_unique_across_reset(self):
        q = ConversionQueue(self.converter)
        first = q.add_task('a.mp4', 'a_out.mp4', ConvertOptions())
        second = q.add_task('b.mp4', 'b_out.mp4', ConvertOptions())
        self.assertEqual((first, second), (1, 2))
        self.assertTrue(q.reset())
        third = q.add_task('c.mp4', 'c_out.mp4', ConvertOptions())
        self.assertEqual(third, 3, 'reset 后 id 不能复用')

    def test_duplicate_task_deduplicated(self):
        q = ConversionQueue(self.converter)
        first = q.add_task('a.mp4', 'out.mp4', ConvertOptions())
        second = q.add_task('./a.mp4', 'out.mp4', ConvertOptions())
        self.assertEqual(first, second)
        self.assertEqual(len(q.tasks), 1)

    def test_add_task_rejected_while_running(self):
        started = threading.Event()
        release = threading.Event()
        self.converter.convert.side_effect = lambda *a, **k: (started.set(), release.wait(3.0), True)[-1]
        q = ConversionQueue(self.converter, max_workers=1)
        q.add_task('a.mp4', 'out.mp4', ConvertOptions())
        holder = {}
        thread = threading.Thread(target=lambda: holder.setdefault('r', q.process()))
        thread.start()
        self.assertTrue(started.wait(3.0))
        self.assertEqual(q.add_task('b.mp4', 'out2.mp4', ConvertOptions()), 0)
        self.assertEqual(len(q.tasks), 1)
        release.set()
        thread.join(3.0)
        self.assertEqual(holder['r'], [True])

    def test_reentrant_process_rejected(self):
        started = threading.Event()
        release = threading.Event()
        calls = []

        def slow(*_args, **_kwargs):
            calls.append(1)
            started.set()
            release.wait(3.0)
            return True

        self.converter.convert.side_effect = slow
        q = ConversionQueue(self.converter, max_workers=1)
        q.add_task('a.mp4', 'out.mp4', ConvertOptions())
        holder = {}
        thread = threading.Thread(target=lambda: holder.setdefault('r', q.process()))
        thread.start()
        self.assertTrue(started.wait(3.0))
        self.assertEqual(q.process(), [], '运行中重复 process() 必须被拒绝')
        release.set()
        thread.join(3.0)
        self.assertEqual(len(calls), 1)
        self.assertEqual(holder['r'], [True])

    def test_reset_rejected_while_running(self):
        started = threading.Event()
        release = threading.Event()
        self.converter.convert.side_effect = lambda *a, **k: (started.set(), release.wait(3.0), True)[-1]
        q = ConversionQueue(self.converter, max_workers=1)
        q.add_task('a.mp4', 'out.mp4', ConvertOptions())
        holder = {}
        thread = threading.Thread(target=lambda: holder.setdefault('r', q.process()))
        thread.start()
        self.assertTrue(started.wait(3.0))
        self.assertFalse(q.reset())
        self.assertEqual(len(q.tasks), 1)
        release.set()
        thread.join(3.0)
        self.assertEqual(holder['r'], [True])

    def test_callback_exception_isolated(self):
        done, all_done = [], []
        self.converter.convert.return_value = True

        def bad_task_done(task, result):
            done.append((task.id, result))
            raise KeyError('callback boom')

        def bad_all_done(success_count, total):
            all_done.append((success_count, total))
            raise ValueError('all done boom')

        q = ConversionQueue(self.converter, on_task_done=bad_task_done,
                            on_all_done=bad_all_done)
        q.add_task('a.mp4', 'a_out.mp4', ConvertOptions())
        q.add_task('b.mp4', 'b_out.mp4', ConvertOptions())
        results = q.process()
        self.assertEqual(results, [True, True])
        self.assertEqual(len(done), 2)
        self.assertEqual(all_done, [(2, 2)])

    def test_callback_exception_does_not_break_skipped_tasks(self):
        done = []

        def bad_task_done(task, result):
            done.append(result)
            raise RuntimeError('boom')

        q = ConversionQueue(self.converter, on_task_done=bad_task_done)
        q.add_task('a.mp4', 'a_out.mp4', ConvertOptions())
        q.add_task('b.mp4', 'b_out.mp4', ConvertOptions())
        q.cancel()
        results = q.process()
        self.assertEqual(results, [None, None])
        self.assertEqual(done, [None, None])
        self.assertEqual(q.cancelled_count, 2)


class _ScopedConverter(MediaConverter):
    """真实 MediaConverter 子类：记录 cleanup/cancel_owner 调用并阻塞 convert。"""

    def __init__(self):
        super().__init__()
        self._ffmpeg_mgr.ffmpeg_path = '/fake/ffmpeg'
        self.cleanup_calls = 0
        self.cancel_owner_calls = []
        self.seen_owner = None
        self.started = threading.Event()
        self.release = threading.Event()

    def cleanup(self):
        self.cleanup_calls += 1
        super().cleanup()

    def cancel_owner(self, owner):
        self.cancel_owner_calls.append(owner)
        super().cancel_owner(owner)

    def convert(self, input_file, output_file, opts, add_to_history=True, owner=None):
        self.seen_owner = owner
        self.started.set()
        self.release.wait(3.0)
        return True


class TestQueueScopedCancel(unittest.TestCase):

    def test_queue_cancel_uses_scoped_cancel_for_real_converter(self):
        conv = _ScopedConverter()
        q = ConversionQueue(conv, max_workers=1)
        q.add_task('in.mp4', 'out.mp4', ConvertOptions())
        holder = {}
        thread = threading.Thread(target=lambda: holder.setdefault('r', q.process()))
        thread.start()
        self.assertTrue(conv.started.wait(3.0))
        scope = conv.seen_owner
        self.assertIsNotNone(scope, '真 converter 应收到 owner 作用域')
        q.cancel()
        self.assertEqual(conv.cancel_owner_calls, [scope])
        self.assertEqual(conv.cleanup_calls, 0, '队列取消不能全局 cleanup 其它任务')
        self.assertFalse(conv._cancel_event.is_set())
        self.assertEqual(conv._cancel_gen, 0)
        conv.release.set()
        thread.join(3.0)
        self.assertFalse(thread.is_alive())
        # process() 结束会 release_owner，作用域取消状态不残留
        self.assertNotIn(scope, conv._cancelled_owners)

    def test_queue_cancel_before_process_does_not_global_cleanup(self):
        conv = _ScopedConverter()
        q = ConversionQueue(conv, max_workers=1)
        q.add_task('in.mp4', 'out.mp4', ConvertOptions())
        q.cancel()
        self.assertEqual(conv.cleanup_calls, 0)
        self.assertEqual(conv.cancel_owner_calls, [])
        self.assertEqual(q.process(), [None])
        self.assertEqual(conv.convert_calls if hasattr(conv, 'convert_calls') else 0, 0)

    def test_queue_falls_back_to_cleanup_for_legacy_converter(self):
        converter = MagicMock()
        converter.convert.return_value = True
        q = ConversionQueue(converter)
        q.add_task('a.mp4', 'out.mp4', ConvertOptions())
        q.cancel()
        converter.cleanup.assert_called_once()
        converter.cancel_owner.assert_not_called()


class TestValidateExtraArgsLegacyContract(unittest.TestCase):
    """保留既有合法用法：白名单标志 + 安全值继续通过"""

    def test_safe_flags_unchanged(self):
        self.assertEqual(validate_extra_args(['-pix_fmt', 'yuv420p']), ['-pix_fmt', 'yuv420p'])
        self.assertEqual(validate_extra_args(['-an', '-sn', '-dn']), ['-an', '-sn', '-dn'])
        self.assertEqual(validate_extra_args(['-movflags', '+faststart']), ['-movflags', '+faststart'])
        self.assertEqual(validate_extra_args([]), [])
        self.assertEqual(validate_extra_args(None), [])


class TestParseSizeHardening(unittest.TestCase):

    def test_fullmatch_and_upper_bound(self):
        self.assertEqual(parse_size('1920x1080junk'), (None, None))
        self.assertEqual(parse_size('1920x1080 '), (1920, 1080))
        self.assertEqual(parse_size('0x1080'), (None, None))
        self.assertEqual(parse_size('999999'), (None, None))
        self.assertEqual(parse_size('16384x16384'), (16384, 16384))
        self.assertEqual(parse_size('16385x1080'), (None, None))
        self.assertEqual(parse_size('x999999'), (None, None))


if __name__ == '__main__':
    unittest.main()
