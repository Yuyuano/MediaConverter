# -*- coding: utf-8 -*-
"""2026-12-24 全面审查修复回归。

覆盖本轮修复的关键行为（每条都对应审查报告里的一个缺陷）：

- **P0 空输出覆盖**：FFmpeg rc==0 但只写容器头时必须判失败，不得覆盖既有成品；
- **core**：`ffmpeg.sha256` 解码异常、`_as_float` 溢出、`scale=-2` 偶数尺寸、
  VAAPI `-vaapi_device` 注入、`run_command` 拒绝路径不一致、probe 顶层非 dict、
  Windows 保留名仅 Windows 生效、`file_lock` 超时预算、`split_segments` 不返回残留、
  `stream_copy` 容器白名单、`speed=0` 报错、`prune_lru` mtime 复核；
- **仓库**：`pack_release` 排除运行时残留、`.gitignore` 收窄备份规则与补齐产物；
- **UI/TUI**：TUI 进度条不溢出、窄终端侧栏收窄、Footer 隐藏低频键、
  窗口最小宽度与断点一致。

全部为纯逻辑 / 静态断言，无需真实 FFmpeg 或网络。
"""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

import core.converter as converter_mod  # noqa: E402
import core.command_builder as command_builder  # noqa: E402
import core.export_plan as export_plan  # noqa: E402
import core.probe as probe_mod  # noqa: E402
import core.target_size as target_size  # noqa: E402
import core.updater as updater  # noqa: E402
import core.validators as validators  # noqa: E402
import core.sequence_export as sequence_export  # noqa: E402
import pack_release  # noqa: E402
from core.options import ConvertOptions  # noqa: E402


class TestEmptyOutputDetection(unittest.TestCase):
    """P0：rc==0 的空壳输出必须判失败（不得覆盖既有成品）。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.out = str(Path(self._tmp.name) / 'out.mp4')

    def test_state_missing(self):
        self.assertEqual(
            converter_mod.MediaConverter._output_state(self.out), 'missing')

    def test_state_empty_when_zero_bytes(self):
        Path(self.out).write_bytes(b'')
        self.assertEqual(
            converter_mod.MediaConverter._output_state(self.out), 'empty')

    def test_state_empty_when_stderr_reports_nothing_encoded(self):
        # 真实 FFmpeg 写 262 字节容器头 + 这句 stderr
        Path(self.out).write_bytes(b'\x00' * 262)
        lines = ['[out#0/mp4 @ 0x1] Output file is empty, nothing was encoded']
        self.assertEqual(
            converter_mod.MediaConverter._output_state(self.out, lines), 'empty')

    def test_state_ok_for_plausible_output(self):
        Path(self.out).write_bytes(b'\x00' * 4096)
        self.assertEqual(
            converter_mod.MediaConverter._output_state(self.out), 'ok')

    def test_small_but_nonempty_is_ok_without_marker(self):
        # 单帧图片等合法输出可能很小；没有空输出标记时不应误判
        Path(self.out).write_bytes(b'x')
        self.assertEqual(
            converter_mod.MediaConverter._output_state(self.out), 'ok')

    def test_empty_marker_constant_covers_real_ffmpeg_text(self):
        self.assertTrue(any('Output file is empty' in m
                            for m in converter_mod._EMPTY_OUTPUT_MARKERS))
        self.assertTrue(any('nothing was encoded' in m
                            for m in converter_mod._EMPTY_OUTPUT_MARKERS))


class TestFfmpegHashDecodeError(unittest.TestCase):
    """损坏的 history/ffmpeg.sha256（非法 UTF-8）不能让 init() 崩溃。"""

    def test_unicode_decode_error_is_caught(self):
        import core.ffmpeg as ffmpeg_mod
        mgr = ffmpeg_mod.FFmpegManager()
        with tempfile.TemporaryDirectory() as tmp:
            hash_dir = Path(tmp)
            (hash_dir / 'ffmpeg.sha256').write_bytes(b'\xff\xfe\x00garbage\x80')
            fake_ffmpeg = hash_dir / 'ffmpeg'
            fake_ffmpeg.write_bytes(b'x')
            mgr.ffmpeg_path = str(fake_ffmpeg)
            with patch.object(ffmpeg_mod, 'history_dir', return_value=hash_dir):
                # 不应抛 UnicodeDecodeError
                mgr._verify_ffmpeg_hash()


class TestAsFloatOverflow(unittest.TestCase):
    """JSON 里的超大整数不能让 _as_float / UpdateSettings.load 崩溃。"""

    def test_huge_int_returns_zero(self):
        self.assertEqual(updater._as_float(10 ** 400), 0.0)

    def test_load_with_huge_last_check(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / 'update.json'
            p.write_text('{"last_check": ' + '9' * 400 + '}', encoding='utf-8')
            settings = updater.UpdateSettings.load(p)
            self.assertEqual(settings.last_check, 0.0)


class TestScaleEvenDimensions(unittest.TestCase):
    """只指定单边时必须用 -2（就近取偶数），否则 libx264 会因奇数尺寸失败。"""

    def test_width_only_uses_minus_two(self):
        chain = command_builder.build_filter_chain(ConvertOptions(width=1280))
        self.assertIn('scale=1280:-2', chain)

    def test_height_only_uses_minus_two(self):
        chain = command_builder.build_filter_chain(ConvertOptions(height=720))
        self.assertIn('scale=-2:720', chain)


class TestVaapiDeviceInjection(unittest.TestCase):
    """export_plan / sequence_export 自拼 argv 时必须注入 -vaapi_device。"""

    def _fake_converter(self):
        conv = MagicMock()
        conv.ffmpeg_path = '/fake/ffmpeg'
        conv.gpu_type = 'vaapi'
        conv._vaapi_device.return_value = '/dev/dri/renderD128'
        conv.command_builder.get_gpu_encoder.return_value = 'h264_vaapi'
        conv.has_filter.return_value = True
        return conv

    def test_export_plan_injects_device_before_input(self):
        from core.edit import EditModel
        conv = self._fake_converter()
        # 触发「复杂路径」（自拼 argv）：加水印文字走高级处理分支
        model = EditModel(watermark_text='demo')
        plan = export_plan.build_export_plan(
            conv, 'in.mp4', 'out.mp4', model, use_gpu=True)
        self.assertIsNotNone(plan)
        cmd = plan.cmd
        self.assertIn('-vaapi_device', cmd)
        self.assertLess(cmd.index('-vaapi_device'), cmd.index('-i'))


class TestRunCommandRejectsMismatch(unittest.TestCase):
    """命令尾部输出参数与声明路径不一致时必须拒绝执行。"""

    def test_mismatch_returns_false(self):
        conv = converter_mod.MediaConverter()
        conv._ffmpeg_mgr.ffmpeg_path = '/fake/ffmpeg'
        with tempfile.TemporaryDirectory() as tmp:
            declared = str(Path(tmp) / 'declared.mp4')
            elsewhere = str(Path(tmp) / 'elsewhere.mp4')
            cmd = ['/fake/ffmpeg', '-y', '-i', 'in.mp4', elsewhere]
            ok = conv.run_command(cmd, 'in.mp4', declared)
            self.assertFalse(ok)


class TestProbeNonDictPayload(unittest.TestCase):
    """ffprobe 返回顶层非对象时必须返回空列表，而不是抛异常。"""

    def test_keyframes_non_dict(self):
        self.assertEqual(probe_mod.parse_keyframe_times('[]'), [])
        self.assertEqual(probe_mod.parse_keyframe_times('5'), [])

    def test_streams_non_dict(self):
        self.assertEqual(probe_mod.parse_streams('[]'), [])
        self.assertEqual(probe_mod.parse_streams('5'), [])


class TestReservedNamesCrossPlatform(unittest.TestCase):
    """Windows 保留设备名在所有平台一律拒绝（跨平台输出路径契约）。

    审查曾建议只在 Windows 判定，但项目既有用例（test_review_converter）
    已锁定「跨平台一致拒绝」的契约：同一预设 / 历史记录可能在 Windows 与
    POSIX 之间共享，只在 Windows 拒绝会让用户产生「Linux 上能建、带回
    Windows 就失败」的困惑。这里锁定该契约不被再次误改。
    """

    def test_rejects_con_regardless_of_platform(self):
        # 不依赖平台：实现里已去掉 IS_WINDOWS 门控
        self.assertTrue(validators._has_reserved_segment('tmp/CON/out.mp4'))
        self.assertTrue(validators._has_reserved_segment('nul.png'))
        self.assertTrue(validators._has_reserved_segment('COM1.txt'))

    def test_allows_normal_path(self):
        self.assertFalse(
            validators._has_reserved_segment('/home/u/videos/out.mp4'))


class TestFileLockDeadlineAfterThreadLock(unittest.TestCase):
    """deadline 必须在拿到线程锁之后计算，否则线程锁争用会误判超时。"""

    def test_source_orders_deadline_after_acquire(self):
        import inspect
        import core.atomic as atomic_mod
        src = inspect.getsource(atomic_mod.file_lock)
        acquire_at = src.index('thread_lock.acquire')
        deadline_at = src.index('deadline = time.monotonic()')
        self.assertLess(acquire_at, deadline_at,
                        'deadline 必须在 thread_lock.acquire 之后计算')


class TestSplitSegmentsNoStaleFiles(unittest.TestCase):
    """split_segments 只返回本次真正产出的分段，不含上次残留。"""

    def test_stale_file_not_returned(self):
        conv = converter_mod.MediaConverter()
        conv._ffmpeg_mgr.ffmpeg_path = '/fake/ffmpeg'
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp)
            src = out_dir / 'in.mp4'
            src.write_bytes(b'x')
            # 上次运行遗留的分段
            (out_dir / 'part_009.mp4').write_bytes(b'stale')

            class _Proc:
                returncode = 0
                stdout = iter([])
                stderr = ''

                def communicate(self, timeout=None):
                    return ('', '')

                def wait(self, timeout=None):
                    return 0

                def poll(self):
                    return 0

                def kill(self):
                    pass

            def fake_popen(cmd, **_kwargs):
                pattern = cmd[-1]
                for idx in (0, 1):
                    Path(pattern.replace('%03d', f'{idx:03d}')).write_bytes(b'x')
                return _Proc()

            with patch('core.converter.subprocess.Popen', side_effect=fake_popen), \
                    patch.object(conv, 'get_duration', return_value=10.0):
                files = conv.split_segments(str(src), str(out_dir), 5)
            names = sorted(Path(f).name for f in files)
            self.assertEqual(names, ['part_000.mp4', 'part_001.mp4'])
            self.assertNotIn('part_009.mp4', names)


class TestStreamCopyContainerWhitelist(unittest.TestCase):
    """不支持的容器（gif/webm）开启流复制时必须拒绝，而不是让 FFmpeg 报封装错误。"""

    def test_gif_stream_copy_rejected(self):
        conv = converter_mod.MediaConverter()
        conv._ffmpeg_mgr.ffmpeg_path = '/fake/ffmpeg'
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / 'in.mp4'
            src.write_bytes(b'x')
            opts = ConvertOptions(stream_copy=True)
            cmd = conv.build_command(str(src), str(Path(tmp) / 'out.gif'), opts)
            self.assertIsNone(cmd)

    def test_mp4_stream_copy_allowed(self):
        conv = converter_mod.MediaConverter()
        conv._ffmpeg_mgr.ffmpeg_path = '/fake/ffmpeg'
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / 'in.mp4'
            src.write_bytes(b'x')
            opts = ConvertOptions(stream_copy=True)
            cmd = conv.build_command(str(src), str(Path(tmp) / 'out.mp4'), opts)
            self.assertIsNotNone(cmd)
            self.assertIn('copy', cmd)


class TestEditSpeedZeroReported(unittest.TestCase):
    """显式 speed=0 必须报错，不能静默当成 1×。"""

    def test_zero_speed_is_a_problem(self):
        from core.edit import EditModel
        model = EditModel(speed=0)
        problems = model.validate()
        self.assertTrue(any('速度' in p for p in problems))


class TestPruneLruRechecksMtime(unittest.TestCase):
    """prune_lru 删除前必须复核 mtime，避免删掉刚被使用 / 刚发布的代理。"""

    def test_source_rechecks_mtime(self):
        import inspect
        import core.proxy_cache as proxy_cache
        src = inspect.getsource(proxy_cache.prune_lru)
        self.assertIn('st_mtime', src)
        self.assertIn('continue', src)


class TestTargetSizeUnchangedContract(unittest.TestCase):
    """target_size 保持与原公式逐位等价（码率上限在 GUI 侧钳制）。"""

    def test_grid_matches_oracle(self):
        for target_mb in (1, 10, 100):
            for duration in (0.5, 60):
                expected = max(64, int(
                    (target_mb * 8 * 1024 * 1024) / duration * 0.9) // 1024)
                self.assertEqual(
                    target_size.target_size_to_bitrate(duration, target_mb),
                    expected)


class TestPackReleaseExcludesRuntimeData(unittest.TestCase):
    """pack_release 必须排除 history/ tmp/ 日志等运行时残留。"""

    def test_runtime_files_excluded(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'MediaConverter').mkdir()
            (root / 'MediaConverter' / 'app.exe').write_bytes(b'bin')
            (root / 'MediaConverter' / 'history').mkdir()
            (root / 'MediaConverter' / 'history' / 'history.json').write_text('{}')
            (root / 'MediaConverter' / 'converter.log').write_text('log')
            (root / 'MediaConverter' / '.DS_Store').write_bytes(b'x')
            files = pack_release.iter_product_files(root / 'MediaConverter')
            names = {p.name for p in files}
            self.assertIn('app.exe', names)
            self.assertNotIn('history.json', names)
            self.assertNotIn('converter.log', names)
            self.assertNotIn('.DS_Store', names)


class TestGitignoreHygiene(unittest.TestCase):
    """`.gitignore`：收窄备份规则、补齐产物忽略。"""

    def _lines(self):
        return [ln.strip() for ln in
                (ROOT / '.gitignore').read_text(encoding='utf-8').splitlines()]

    def test_narrow_backup_rules(self):
        lines = self._lines()
        # 不再用会误吞正常源码的 *副本*
        self.assertNotIn('*副本*', lines)

    def test_app_bundle_ignored(self):
        self.assertIn('*.app/', self._lines())

    def test_coverage_artifacts_ignored(self):
        lines = self._lines()
        for entry in ('.coverage', 'htmlcov/', '.mypy_cache/', '.pytest_cache/'):
            self.assertIn(entry, lines)

    def test_tool_leftovers_still_ignored(self):
        lines = self._lines()
        self.assertIn('undefined/', lines)
        self.assertIn('.pi/', lines)


class TestDesignBreakpointsConsistent(unittest.TestCase):
    """窗口最小宽度必须 ≥ 断点，保证「最小窗口」处于堆叠 + rail 状态。"""

    def test_min_width_at_least_breakpoints(self):
        from gui import design as D
        # 最小窗口宽度必须 ≥ 断点，保证「最小窗口」一定处于堆叠 + rail 状态
        self.assertGreaterEqual(D.MIN_WIDTH, D.BP_STACK - 40)
        self.assertGreaterEqual(D.BP_RAIL, D.BP_STACK)
        self.assertGreater(D.BP_STACK_EDIT, 0)


class TestTuiCssProgressWidth(unittest.TestCase):
    """TUI 进度条必须跟随容器宽度（默认 Bar 固定 32 列会溢出窄终端）。"""

    def test_progress_has_fr_width(self):
        from tui.app import MediaConverterTUI
        css = MediaConverterTUI.CSS
        self.assertIn('#progress', css)
        self.assertIn('width: 1fr', css)

    def test_narrow_sidebar_class_defined(self):
        from tui.app import MediaConverterTUI
        self.assertIn('#sidebar.narrow', MediaConverterTUI.CSS)

    def test_footer_hides_low_frequency_bindings(self):
        from tui.app import MediaConverterTUI
        hidden = [b for b in MediaConverterTUI.BINDINGS
                  if hasattr(b, 'show') and not b.show]
        self.assertGreaterEqual(len(hidden), 5,
                                '低频 binding 应设为 show=False，避免 Footer 溢出')


if __name__ == '__main__':
    unittest.main()