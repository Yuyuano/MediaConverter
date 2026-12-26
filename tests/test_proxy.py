"""720p 预览代理测试：缓存管理、命令构建与后台 worker。

测试原则：

* **不启动真实 FFmpeg**：命令只做字符串断言，worker 的 ``subprocess.Popen`` 全部
  mock，输出文件由假进程在启动时写入；
* **不写系统 %TEMP% 下的应用目录**：缓存用例用 ``paths.override_data_root`` 把
  数据根目录钉到临时目录，结束时 ``reset_cache``；
* 不依赖网络与 GPU。
"""
import io
import os
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import paths  # noqa: E402
from core import platform_compat as pc  # noqa: E402
from core import proxy_cache  # noqa: E402
from core.proxy import (  # noqa: E402
    PROXY_CRF,
    PROXY_HEIGHT,
    build_proxy_command,
    smart_needs_proxy,
    target_size,
)
from gui.workers.proxy_worker import ProxyWorker  # noqa: E402


# ---------------------------------------------------------------- 通用夹具

class _ProxyDataRootCase(unittest.TestCase):
    """把运行时数据根目录钉到临时目录（代理只能落在它的 tmp/proxy 下）"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix='mediaconverter-proxy-')
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)
        self.root = self.base / 'data'
        paths.override_data_root(self.root)
        self.addCleanup(paths.reset_cache)
        self.tmp = paths.tmp_dir()

    def make_source(self, name: str = 'source.mp4',
                    content: bytes = b'source-bytes') -> Path:
        """在临时目录里造一个源文件（只需要 stat，内容随意）"""
        path = self.base / name
        path.write_bytes(content)
        return path


class _FakeProcess:
    """假 FFmpeg 进程：stdout 可迭代，支持 worker 用到的进程接口"""

    def __init__(self, lines=(), returncode=0, stdout=None):
        if stdout is None:
            stdout = io.StringIO(''.join(f'{line}\n' for line in lines))
        self.stdout = stdout
        self.returncode = returncode
        self._running = returncode is None
        self.terminated = False
        self.killed = False
        self.waited = False

    def poll(self):
        return None if self._running else self.returncode

    def wait(self, timeout=None):
        self.waited = True
        if self._running:
            raise subprocess.TimeoutExpired('ffmpeg', timeout)
        return self.returncode

    def terminate(self):
        self.terminated = True
        self._running = False
        self.returncode = -15

    def kill(self):
        self.killed = True
        self._running = False
        self.returncode = -9


class _InterruptingStream:
    """可迭代的假 stdout：每产出下一行之前调用 ``worker.cancel()``"""

    def __init__(self, lines, worker):
        self._lines = list(lines)
        self._worker = worker
        self.closed = False

    def __iter__(self):
        for line in self._lines:
            yield f'{line}\n'
            self._worker.cancel()

    def close(self):
        self.closed = True


# ---------------------------------------------------------------- 目录与 key

class TestProxyDir(_ProxyDataRootCase):
    """代理目录固定为 tmp/proxy，绝不直接用系统 %TEMP%"""

    def test_proxy_dir_under_tmp(self):
        directory = proxy_cache.proxy_dir()
        self.assertTrue(directory.is_dir())
        self.assertEqual(directory, self.tmp / 'proxy')
        self.assertEqual(directory.parent, paths.tmp_dir())
        self.assertEqual(directory.name, proxy_cache.PROXY_SUBDIR)

    def test_proxy_dir_not_system_temp(self):
        directory = proxy_cache.proxy_dir()
        # 解析后必须还在数据根目录内
        self.assertTrue(str(directory.resolve()).startswith(str(self.root.resolve())))
        # 不是 %TEMP%/proxy 这种直接落在系统临时目录的位置
        system_proxy = Path(tempfile.gettempdir()).resolve() / proxy_cache.PROXY_SUBDIR
        self.assertNotEqual(directory.resolve(), system_proxy)

    def test_proxy_dir_never_calls_system_tempfile_helper(self):
        """proxy_dir 只经 core.paths.tmp_dir；即便 tempfile.gettempdir 指向别处也不影响"""
        sentinel = self.base / 'system-temp-sentinel'
        with patch('tempfile.gettempdir', return_value=str(sentinel)):
            directory = proxy_cache.proxy_dir()
            proxy_cache.cache_key(str(self.base / 'missing.mp4'))
            self.assertEqual(proxy_cache.total_bytes(), 0)
        self.assertEqual(directory, self.tmp / 'proxy')
        self.assertFalse(str(directory.resolve()).startswith(str(sentinel.resolve())))

    def test_cache_constants(self):
        self.assertEqual(proxy_cache.PROXY_SUBDIR, 'proxy')
        self.assertEqual(proxy_cache.MAX_CACHE_BYTES, 2 * 1024 ** 3)

    def test_proxy_dir_is_private_on_posix(self):
        """代理目录在 POSIX 下必须按 0700 创建（防其它用户预置文件 / 读取）"""
        if pc.IS_WINDOWS:
            self.skipTest('POSIX 权限位语义')
        directory = proxy_cache.proxy_dir()
        self.assertEqual(stat.S_IMODE(directory.stat().st_mode), 0o700)


class TestCacheKey(_ProxyDataRootCase):
    """cache_key：路径 + mtime + size + 720p 的稳定摘要"""

    def test_key_is_stable_hex(self):
        source = self.make_source()
        first = proxy_cache.cache_key(str(source))
        second = proxy_cache.cache_key(str(source))
        self.assertEqual(first, second)
        self.assertEqual(len(first), 20)
        int(first, 16)  # 必须是十六进制

    def test_key_uses_absolute_path(self):
        source = self.make_source()
        dotted = source.parent / 'sub' / '..' / source.name
        self.assertEqual(proxy_cache.cache_key(str(dotted)),
                         proxy_cache.cache_key(str(source)))

    def test_key_changes_after_file_changes(self):
        source = self.make_source()
        before = proxy_cache.cache_key(str(source))
        source.write_bytes(b'changed-content-longer-than-before')
        stat = source.stat()
        os.utime(source, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000_000))
        after = proxy_cache.cache_key(str(source))
        self.assertNotEqual(before, after)

    def test_missing_file_still_stable(self):
        missing = self.base / 'missing.mp4'
        first = proxy_cache.cache_key(str(missing))
        second = proxy_cache.cache_key(str(missing))
        self.assertEqual(first, second)
        self.assertEqual(len(first), 20)
        self.assertNotEqual(first, proxy_cache.cache_key(str(self.base / 'other.mp4')))


# ---------------------------------------------------------------- 缓存文件操作

class TestProxyCacheFiles(_ProxyDataRootCase):
    """is_cached / total / list / touch / remove / clear"""

    def test_proxy_path_layout(self):
        source = self.make_source()
        path = proxy_cache.proxy_path(str(source))
        self.assertEqual(path.parent, proxy_cache.proxy_dir())
        self.assertEqual(path.name, proxy_cache.cache_key(str(source)) + '.mp4')

    def test_is_cached_requires_non_empty_file(self):
        source = self.make_source()
        self.assertFalse(proxy_cache.is_cached(str(source)))
        path = proxy_cache.proxy_path(str(source))
        path.write_bytes(b'')
        self.assertFalse(proxy_cache.is_cached(str(source)))
        path.write_bytes(b'proxy')
        self.assertTrue(proxy_cache.is_cached(str(source)))
        self.assertEqual(proxy_cache.total_bytes(), 5)

    def test_entries_and_remove(self):
        source = self.make_source()
        path = proxy_cache.proxy_path(str(source))
        path.write_bytes(b'x' * 123)

        entries = proxy_cache.list_entries()
        self.assertEqual(len(entries), 1)
        entry_path, size, mtime = entries[0]
        self.assertEqual(entry_path, path)
        self.assertEqual(size, 123)
        self.assertIsInstance(mtime, float)

        self.assertTrue(proxy_cache.remove(str(source)))
        self.assertFalse(path.exists())
        self.assertFalse(proxy_cache.remove(str(source)))
        self.assertEqual(proxy_cache.total_bytes(), 0)

    def test_touch_updates_mtime(self):
        source = self.make_source()
        path = proxy_cache.proxy_path(str(source))
        path.write_bytes(b'x')
        old = time.time() - 3600
        os.utime(path, (old, old))
        proxy_cache.touch(path)
        self.assertGreater(path.stat().st_mtime, old + 60)

    def test_clear_only_removes_proxy_files(self):
        source = self.make_source()
        proxy = proxy_cache.proxy_path(str(source))
        proxy.write_bytes(b'abc')
        keep = self.tmp / 'keep.bin'
        keep.write_bytes(b'keep')

        self.assertEqual(proxy_cache.clear(), 3)
        self.assertFalse(proxy.exists())
        self.assertTrue(keep.exists())
        self.assertEqual(proxy_cache.total_bytes(), 0)

    def test_clear_skips_directories(self):
        directory = proxy_cache.proxy_dir()
        nested = directory / 'nested'
        nested.mkdir()
        (nested / 'x.mp4').write_bytes(b'x')
        self.assertEqual(proxy_cache.clear(), 0)
        self.assertTrue(nested.is_dir())

    def test_cache_lock_serializes_same_key(self):
        """同一 key 的第二个生成者在锁超时后失败，而不是并发覆盖同一代理"""
        source = self.make_source()
        results = []

        def contender():
            try:
                with proxy_cache.cache_lock(str(source), timeout=0.2):
                    results.append('acquired')
            except TimeoutError:
                results.append('timeout')

        with proxy_cache.cache_lock(str(source), timeout=2.0):
            thread = threading.Thread(target=contender)
            thread.start()
            thread.join(timeout=5)
        self.assertEqual(results, ['timeout'])

    def test_new_partial_path_is_unique_and_hidden(self):
        source = self.make_source()
        output = proxy_cache.proxy_path(str(source))
        first = proxy_cache.new_partial_path(output)
        second = proxy_cache.new_partial_path(output)
        self.assertNotEqual(first, second)
        self.assertEqual(first.parent, output.parent)
        self.assertTrue(first.name.startswith('.'))
        self.assertTrue(first.name.endswith('.part'))


class TestPruneLru(_ProxyDataRootCase):
    """prune_lru：按 mtime 从旧到新淘汰"""

    def _entry(self, name: str, size: int, age: float) -> Path:
        path = proxy_cache.proxy_dir() / name
        path.write_bytes(b'x' * size)
        stamp = time.time() - age
        os.utime(path, (stamp, stamp))
        return path

    def test_removes_oldest_until_under_limit(self):
        old = self._entry('old.mp4', 100, 300)
        mid = self._entry('mid.mp4', 100, 200)
        new = self._entry('new.mp4', 100, 100)

        freed = proxy_cache.prune_lru(limit_bytes=250)
        self.assertEqual(freed, 100)
        self.assertFalse(old.exists())
        self.assertTrue(mid.exists())
        self.assertTrue(new.exists())
        self.assertEqual(proxy_cache.total_bytes(), 200)

    def test_keeps_everything_when_under_limit(self):
        old = self._entry('old.mp4', 100, 300)
        new = self._entry('new.mp4', 100, 100)
        self.assertEqual(proxy_cache.prune_lru(limit_bytes=1000), 0)
        self.assertTrue(old.exists())
        self.assertTrue(new.exists())

    def test_drops_multiple_old_files(self):
        old = self._entry('old.mp4', 100, 300)
        mid = self._entry('mid.mp4', 100, 200)
        new = self._entry('new.mp4', 100, 100)

        freed = proxy_cache.prune_lru(limit_bytes=50)
        self.assertEqual(freed, 300)
        self.assertFalse(old.exists())
        self.assertFalse(mid.exists())
        self.assertFalse(new.exists())

    def test_non_positive_limit_clears_all(self):
        first = self._entry('a.mp4', 100, 300)
        second = self._entry('b.mp4', 100, 100)
        self.assertEqual(proxy_cache.prune_lru(limit_bytes=0), 200)
        self.assertFalse(first.exists())
        self.assertFalse(second.exists())
        self.assertEqual(proxy_cache.prune_lru(limit_bytes=-1), 0)


# ---------------------------------------------------------------- 目标尺寸

class TestTargetSize(unittest.TestCase):
    """target_size：720p 边界、不放大、偶数、异常返回 (0, 0)"""

    def test_landscape_to_720p(self):
        self.assertEqual(target_size(3840, 2160), (1280, 720))
        self.assertEqual(target_size(1920, 1080), (1280, 720))
        self.assertEqual(target_size(2560, 1440), (1280, 720))

    def test_portrait_to_720p(self):
        width, height = target_size(1080, 1920)
        self.assertEqual(height, 720)
        self.assertIn(width, (404, 406))  # 理论 405，取偶后落在附近
        self.assertEqual(width % 2, 0)
        self.assertEqual(target_size(720, 1280), (404, 720))

    def test_no_upscale(self):
        self.assertEqual(target_size(1280, 720), (1280, 720))
        self.assertEqual(target_size(640, 360), (640, 360))

    def test_odd_dimensions_become_even(self):
        width, height = target_size(1281, 721)
        self.assertEqual(height, 720)
        self.assertEqual(width % 2, 0)
        self.assertLessEqual(abs(width - 1280), 2)

    def test_invalid_dimensions(self):
        for args in ((0, 1080), (1920, 0), (-1, 100), (None, 1080), (1920, 'bad')):
            with self.subTest(args=args):
                self.assertEqual(target_size(*args), (0, 0))

    def test_custom_max_height(self):
        self.assertEqual(target_size(3840, 2160, max_height=1080), (1920, 1080))
        self.assertEqual(target_size(640, 360, max_height=360), (640, 360))

    def test_extreme_aspect_ratio_falls_back(self):
        """极宽 / 极窄 / 1px 源不放大：返回 (0, 0) 交给有界兜底表达式"""
        self.assertEqual(target_size(100000, 100), (0, 0))
        self.assertEqual(target_size(1, 1), (0, 0))
        self.assertEqual(target_size(1, 2), (0, 0))
        self.assertEqual(target_size(99999, 1000, max_height=720), (0, 0))


class TestSmartNeedsProxy(unittest.TestCase):
    """smart_needs_proxy：与页面智能档阈值一致"""

    def test_small_sources_do_not_need_proxy(self):
        self.assertFalse(smart_needs_proxy(1920, 1080))
        self.assertFalse(smart_needs_proxy(1280, 720))
        self.assertFalse(smart_needs_proxy(1920, 1080, 5_000_000))

    def test_4k_needs_proxy(self):
        self.assertTrue(smart_needs_proxy(3840, 2160))
        self.assertTrue(smart_needs_proxy(2560, 1080))

    def test_high_bitrate_needs_proxy(self):
        self.assertTrue(smart_needs_proxy(1280, 720, 25_000_000))
        # 阈值是「大于 20 Mbps」，恰好 20 Mbps 不触发
        self.assertFalse(smart_needs_proxy(1280, 720, 20_000_000))

    def test_width_or_height_over_limit(self):
        self.assertTrue(smart_needs_proxy(2000, 800))
        self.assertTrue(smart_needs_proxy(800, 1200))

    def test_unknown_dimensions(self):
        self.assertFalse(smart_needs_proxy(0, 0))
        self.assertFalse(smart_needs_proxy(None, None, None))


# ---------------------------------------------------------------- 命令构建

class TestBuildProxyCommand(unittest.TestCase):
    """build_proxy_command：参数齐全、720p、音频分支、不硬编码 ffmpeg.exe"""

    FFMPEG = '/opt/tools/ffmpeg'
    OUTPUT = 'proxy out.mp4'

    def build(self, **kwargs):
        return build_proxy_command(self.FFMPEG, 'in.mov', self.OUTPUT, **kwargs)

    @staticmethod
    def value_after(command, option):
        return command[command.index(option) + 1]

    def test_core_arguments(self):
        command = self.build(source_width=3840, source_height=2160)
        self.assertEqual(command[0], self.FFMPEG)
        self.assertEqual(command[-1], self.OUTPUT)
        for token in ('-hide_banner', '-nostdin', '-y', '-nostats'):
            self.assertIn(token, command)
        self.assertEqual(self.value_after(command, '-i'), 'in.mov')
        self.assertEqual(self.value_after(command, '-vf'),
                         'scale=1280:720:flags=bicubic,format=yuv420p')
        self.assertEqual(self.value_after(command, '-c:v'), 'libx264')
        self.assertEqual(self.value_after(command, '-preset'), 'veryfast')
        self.assertEqual(self.value_after(command, '-crf'), str(PROXY_CRF))
        self.assertEqual(self.value_after(command, '-g'), '48')
        self.assertEqual(self.value_after(command, '-keyint_min'), '48')
        self.assertEqual(self.value_after(command, '-sc_threshold'), '0')
        self.assertEqual(self.value_after(command, '-fps_mode'), 'vfr')
        self.assertEqual(self.value_after(command, '-pix_fmt'), 'yuv420p')
        self.assertEqual(self.value_after(command, '-threads'), '2')
        self.assertEqual(self.value_after(command, '-progress'), 'pipe:1')
        self.assertEqual(self.value_after(command, '-movflags'), '+faststart')
        # 输出常为 ``*.part`` 临时名，必须显式指定 mp4 容器（FFmpeg 无法从扩展名推断）
        self.assertEqual(self.value_after(command, '-f'), 'mp4')
        self.assertIn('720', self.value_after(command, '-vf'))
        self.assertEqual(PROXY_HEIGHT, 720)

    def test_does_not_hardcode_executable(self):
        command = build_proxy_command('C:/tools/ffmpeg', 'in.mov', 'out.mp4')
        self.assertEqual(command[0], 'C:/tools/ffmpeg')
        self.assertNotIn('ffmpeg.exe', ' '.join(command))

    def test_audio_mapping_and_codec(self):
        command = self.build()
        maps = [command[index + 1]
                for index, token in enumerate(command) if token == '-map']
        self.assertEqual(maps, ['0:v:0', '0:a:0?'])
        self.assertEqual(self.value_after(command, '-c:a'), 'aac')
        self.assertEqual(self.value_after(command, '-b:a'), '128k')
        self.assertEqual(self.value_after(command, '-ac'), '2')
        self.assertNotIn('-an', command)

    def test_no_audio_uses_an(self):
        command = self.build(has_audio=False)
        self.assertIn('-an', command)
        self.assertNotIn('-c:a', command)
        self.assertNotIn('0:a:0?', command)

    def test_unknown_source_size_uses_fallback_scale(self):
        command = self.build(source_width=0, source_height=0)
        self.assertEqual(
            self.value_after(command, '-vf'),
            'scale=1280:720:force_original_aspect_ratio=decrease:'
            'force_divisible_by=2,format=yuv420p')

    def test_threads_override(self):
        self.assertEqual(self.value_after(self.build(threads=4), '-threads'), '4')
        # 非法线程数回退默认值
        self.assertEqual(self.value_after(self.build(threads=0), '-threads'), '2')

    def test_extreme_source_uses_bounded_fallback_scale(self):
        command = build_proxy_command(
            self.FFMPEG, 'in.mov', 'out.mp4',
            source_width=100000, source_height=100)
        vf = self.value_after(command, '-vf')
        self.assertIn('force_original_aspect_ratio=decrease', vf)
        self.assertIn('1280:720', vf)

    def test_rejects_symlink_output(self):
        """输出是符号链接时拒绝构建命令（防 -y 跟随预置链接覆盖任意文件）"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            victim = root / 'victim.bin'
            victim.write_bytes(b'keep')
            link = root / 'proxy.mp4'
            try:
                os.symlink(victim, link)
            except (OSError, NotImplementedError):
                self.skipTest('当前环境无法创建符号链接')
            with self.assertRaises(ValueError):
                build_proxy_command(self.FFMPEG, 'in.mov', str(link))


# ---------------------------------------------------------------- worker

class TestProxyWorker(unittest.TestCase):
    """ProxyWorker：全部 mock subprocess.Popen，不启动真实 FFmpeg"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix='mediaconverter-proxy-worker-')
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)
        # 缓存锁 / 临时文件路径按数据根目录解析，测试钉到临时目录（不写项目 tmp/）
        paths.override_data_root(self.dir / 'data')
        self.addCleanup(paths.reset_cache)
        self.source = self.dir / 'source.mp4'
        self.source.write_bytes(b'source')
        self.output = self.dir / 'proxy.mp4'
        self.converter = MagicMock()
        self.converter.ffmpeg_path = '/fake/ffmpeg'

    def _worker(self, **kwargs):
        return ProxyWorker(self.converter, str(self.source), str(self.output), **kwargs)

    @staticmethod
    def _connect(worker):
        progress, ready, failed = [], [], []
        worker.progress.connect(progress.append)
        worker.ready.connect(lambda source, path: ready.append((source, path)))
        worker.failed.connect(lambda source, reason: failed.append((source, reason)))
        return progress, ready, failed

    def test_success_emits_progress_and_ready(self):
        process = _FakeProcess(
            ['out_time_ms=2500000', 'out_time_us=5000000', 'progress=end'])
        worker = self._worker(duration=10.0)
        progress, ready, failed = self._connect(worker)
        captured = {}

        def fake_popen(command, **kwargs):
            captured['command'] = command
            captured['kwargs'] = kwargs
            # FFmpeg 现在先写随机 .part 临时文件，成功后由 worker 原子发布
            Path(command[-1]).write_bytes(b'proxy-bytes')
            return process

        with patch('gui.workers.proxy_worker.subprocess.Popen',
                   side_effect=fake_popen):
            worker.run()

        self.assertEqual(progress, [25, 50, 100])
        self.assertEqual(ready, [(str(self.source), str(self.output))])
        self.assertEqual(failed, [])
        self.converter.register_process.assert_called_once_with(process)
        self.converter.unregister_process.assert_called_once_with(process)
        self.assertTrue(process.waited)
        self.assertFalse(process.terminated)

        # 不弹窗：与平台兼容层给出的关键字保持一致
        for key, value in pc.no_window_kwargs().items():
            self.assertEqual(captured['kwargs'].get(key), value)
        self.assertEqual(captured['kwargs'].get('stderr'), subprocess.STDOUT)
        # 命令输出目标是不可预测的临时文件（不是正式代理路径）
        part = captured['command'][-1]
        self.assertNotEqual(part, str(self.output))
        self.assertTrue(part.endswith('.part'), part)
        self.assertEqual(self.output.read_bytes(), b'proxy-bytes')
        self.assertEqual(list(self.dir.glob('*.part')), [])

    def test_unknown_duration_emits_indeterminate(self):
        process = _FakeProcess(['out_time_ms=1000000', 'progress=end'])
        worker = self._worker(duration=0.0)
        progress, ready, _failed = self._connect(worker)

        def fake_popen(command, **_kwargs):
            Path(command[-1]).write_bytes(b'proxy')
            return process

        with patch('gui.workers.proxy_worker.subprocess.Popen',
                   side_effect=fake_popen):
            worker.run()

        self.assertEqual(progress[0], -1)
        self.assertEqual(progress[-1], 100)
        self.assertEqual(len(ready), 1)

    def test_failure_removes_partial_and_emits_failed(self):
        process = _FakeProcess(['Error: No space left on device'], returncode=1)
        worker = self._worker(duration=10.0)
        _progress, ready, failed = self._connect(worker)

        def fake_popen(command, **_kwargs):
            Path(command[-1]).write_bytes(b'partial')
            return process

        with patch('gui.workers.proxy_worker.subprocess.Popen',
                   side_effect=fake_popen):
            worker.run()

        self.assertFalse(self.output.exists())
        self.assertEqual(list(self.dir.glob('*.part')), [], '失败后必须清理 .part 临时文件')
        self.assertEqual(ready, [])
        self.assertEqual(len(failed), 1)
        self.assertEqual(failed[0][0], str(self.source))
        self.assertIn('磁盘空间不足', failed[0][1])
        self.converter.unregister_process.assert_called_once_with(process)

    def test_returncode_zero_but_empty_output_is_failure(self):
        process = _FakeProcess([], returncode=0)
        worker = self._worker(duration=10.0)
        _progress, ready, failed = self._connect(worker)
        with patch('gui.workers.proxy_worker.subprocess.Popen',
                   return_value=process):
            worker.run()
        self.assertEqual(ready, [])
        self.assertEqual(len(failed), 1)
        self.assertIn('输出文件为空', failed[0][1])

    def test_popen_error_emits_failed(self):
        worker = self._worker(duration=10.0)
        _progress, ready, failed = self._connect(worker)
        with patch('gui.workers.proxy_worker.subprocess.Popen',
                   side_effect=OSError('spawn failed')):
            worker.run()
        self.assertEqual(ready, [])
        self.assertEqual(len(failed), 1)
        self.assertIn('无法启动 FFmpeg', failed[0][1])
        self.converter.register_process.assert_not_called()
        self.converter.unregister_process.assert_not_called()

    def test_missing_ffmpeg_emits_failed(self):
        self.converter.ffmpeg_path = None
        self.converter.init.return_value = False
        worker = self._worker(duration=10.0)
        _progress, ready, failed = self._connect(worker)
        with patch('gui.workers.proxy_worker.subprocess.Popen') as popen:
            worker.run()
        popen.assert_not_called()
        self.assertEqual(ready, [])
        self.assertEqual(len(failed), 1)
        self.assertIn('未找到 FFmpeg', failed[0][1])
        self.converter.init.assert_called_once()

    def test_cancel_terminates_running_process(self):
        process = _FakeProcess([], returncode=None)
        worker = self._worker(duration=10.0)
        worker._process = process
        worker.cancel()
        self.assertTrue(process.terminated)

    def test_cancel_before_run_skips_popen(self):
        """先 cancel 再 run（Qt 中断标志在未 start 时不生效，worker 必须自己记住）"""
        worker = self._worker(duration=10.0)
        worker.cancel()
        self.assertTrue(worker.isInterruptionRequested())
        progress, ready, failed = self._connect(worker)
        with patch('gui.workers.proxy_worker.subprocess.Popen') as popen:
            worker.run()
        popen.assert_not_called()
        self.assertEqual((progress, ready, failed), ([], [], []))

    def test_cancel_midway_terminates_and_removes_partial(self):
        worker = self._worker(duration=10.0)
        stream = _InterruptingStream(
            ['out_time_ms=1000000', 'out_time_ms=2000000'], worker)
        process = _FakeProcess(stdout=stream, returncode=None)
        progress, ready, failed = self._connect(worker)

        def fake_popen(command, **_kwargs):
            Path(command[-1]).write_bytes(b'partial')
            return process

        with patch('gui.workers.proxy_worker.subprocess.Popen',
                   side_effect=fake_popen):
            worker.run()

        self.assertTrue(process.terminated)
        self.assertTrue(stream.closed)
        self.assertFalse(self.output.exists())
        self.assertEqual(list(self.dir.glob('*.part')), [], '取消后必须清理 .part 临时文件')
        self.assertEqual(ready, [])
        self.assertEqual(failed, [])
        self.assertIn(10, progress)

    def test_command_uses_source_info(self):
        """worker 把源分辨率 / 有无音轨传给 build_proxy_command"""
        process = _FakeProcess([], returncode=0)
        worker = self._worker(duration=1.0, source_width=3840,
                              source_height=2160, has_audio=False)
        _progress, ready, _failed = self._connect(worker)
        captured = {}

        def fake_popen(command, **_kwargs):
            captured['command'] = command
            Path(command[-1]).write_bytes(b'proxy')
            return process

        with patch('gui.workers.proxy_worker.subprocess.Popen',
                   side_effect=fake_popen):
            worker.run()

        self.assertIn('-an', captured['command'])
        self.assertNotEqual(captured['command'][-1], str(self.output))
        self.assertEqual(self.output.read_bytes(), b'proxy')
        self.assertIn('scale=1280:720:flags=bicubic,format=yuv420p',
                      captured['command'])
        self.assertEqual(len(ready), 1)

    def test_symlink_target_is_rejected_without_overwriting(self):
        """正式代理路径是符号链接时拒绝发布，链接指向的外部文件保持原样"""
        external = self.dir / 'external.bin'
        external.write_bytes(b'keep')
        try:
            os.symlink(external, self.output)
        except (OSError, NotImplementedError):
            self.skipTest('当前环境无法创建符号链接')
        process = _FakeProcess([], returncode=0)
        worker = self._worker(duration=1.0)
        _progress, ready, failed = self._connect(worker)

        def fake_popen(command, **_kwargs):
            Path(command[-1]).write_bytes(b'evil-proxy')
            return process

        with patch('gui.workers.proxy_worker.subprocess.Popen',
                   side_effect=fake_popen):
            worker.run()

        self.assertEqual(ready, [])
        self.assertEqual(len(failed), 1)
        self.assertIn('保存预览代理失败', failed[0][1])
        self.assertEqual(external.read_bytes(), b'keep', '符号链接目标不能被覆盖')
        self.assertEqual(list(self.dir.glob('*.part')), [])


if __name__ == '__main__':
    unittest.main()
