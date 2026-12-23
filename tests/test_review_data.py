"""审查报告 data 域修复回归测试。

覆盖：
* P1 core #17 / P2 #5：``atomic_write_text`` 异常清理临时文件、保留原权限位；
* P1 core #11：presets / history / app_settings 的进程内 + 跨进程锁，
  ``app_settings`` 锁内重读合并；
* P2 #4：history / app_settings / presets / import_presets 的 JSON 大小、条目、
  深度上限与 NaN/Infinity 拒绝，``load_history`` 按 ``max_history`` 截断；
* P2 #9：系统临时目录回落使用独占私有目录，不返回共享临时根；
* P2 #10：``app_settings`` 路径字段校验（``default_output_dir`` 走
  ``validate_output_dir``、``background_image`` 规范化）；
* P2 #15 paths 侧：Windows 长路径 ``\\\\?\\`` 辅助、``is_within_directory`` 根约束；
* P2 #11（paths 侧通用辅助）：``cleanup_stale_tmp`` 安全清理（editor 域的
  ``cleanup_stale`` 为启动接线入口，本函数为可选通用工具）。

只写测试自建临时目录，不碰项目真实 ``history/`` 与 ``tmp/``。
"""

import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

from core import app_settings, atomic, paths, presets  # noqa: E402
from core import platform_compat as pc  # noqa: E402
from core.app_settings import AppSettings  # noqa: E402
from core.atomic import (  # noqa: E402
    MAX_JSON_FILE_BYTES,
    atomic_write_text,
    file_lock,
    read_json_limited,
)
from core.history import MAX_HISTORY_FILE_RECORDS, HistoryManager  # noqa: E402
from core.options import ConvertOptions  # noqa: E402
from core.validators import validate_output_dir  # noqa: E402


def _ext(path: Path) -> Path:
    """测试清理用：Windows 上强制加 ``\\\\?\\`` 前缀（避免超长路径无法删除）。"""
    if not pc.IS_WINDOWS:
        return path
    text = os.path.abspath(str(path))
    if text.startswith('\\\\?\\'):
        return Path(text)
    if text.startswith('\\\\'):
        return Path('\\\\?\\UNC\\' + text[2:])
    return Path('\\\\?\\' + text)


class _TempDirCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix='mediaconverter-data-review-')
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)


# ---------------------------------------------------------------- atomic_write_text

class AtomicWriteReviewTests(_TempDirCase):
    def test_read_json_limited_rejects_nonfinite_deep_and_oversized(self):
        path = self.dir / 'data.json'
        for text in (
            '{"a": NaN}', '{"a": Infinity}', '{"a": -Infinity}',
            '{"a": 1e9999}', '[' * 200 + ']' * 200,
        ):
            path.write_text(text, encoding='utf-8')
            with self.assertRaises(ValueError, msg=text[:20]):
                read_json_limited(path, max_depth=32)
        path.write_bytes(b'1' * (MAX_JSON_FILE_BYTES + 1))
        with self.assertRaises(ValueError):
            read_json_limited(path)
        path.write_text('{"a": 29.97, "b": [1, 2, 3]}', encoding='utf-8')
        self.assertEqual(
            read_json_limited(path), {'a': 29.97, 'b': [1, 2, 3]})
        with self.assertRaises(FileNotFoundError):
            read_json_limited(self.dir / 'missing.json')

    def test_encode_error_cleans_temp_and_keeps_old_target(self):
        target = self.dir / 'history.json'
        target.write_text('old', encoding='utf-8')
        with self.assertRaises(UnicodeEncodeError):
            atomic_write_text(target, '中文内容', encoding='ascii')
        self.assertEqual(target.read_text(encoding='utf-8'), 'old')
        self.assertEqual(list(self.dir.glob('.history.json.*.tmp')), [],
                         '编码失败必须清理临时文件')

    def test_base_exception_cleans_temp(self):
        target = self.dir / 'presets.json'
        with patch.object(atomic.os, 'replace', side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                atomic_write_text(target, '{}')
        self.assertFalse(target.exists())
        self.assertEqual(list(self.dir.glob('.presets.json.*.tmp')), [])

    def test_oserror_during_replace_cleans_temp(self):
        target = self.dir / 'a.json'
        with patch.object(atomic.os, 'replace', side_effect=OSError('boom')):
            with self.assertRaises(OSError):
                atomic_write_text(target, '{}')
        self.assertEqual(list(self.dir.glob('.a.json.*.tmp')), [])

    @unittest.skipIf(pc.IS_WINDOWS, 'POSIX 权限位语义')
    def test_preserves_existing_mode_and_new_file_mode(self):
        target = self.dir / 'presets.json'
        atomic_write_text(target, '{}')
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o644)
        os.chmod(target, 0o600)
        atomic_write_text(target, '{"v": 2}')
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o600,
                         '替换前必须恢复目标原有权限位')
        os.chmod(target, 0o640)
        atomic_write_text(target, '{"v": 3}')
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o640)
        other = self.dir / 'other.json'
        atomic_write_text(other, '{}')
        self.assertEqual(stat.S_IMODE(other.stat().st_mode), 0o644,
                         '新文件应为常规 0644，而不是 mkstemp 的 0600')

    def test_long_path_roundtrip_and_lock(self):
        """Windows 超长路径（>260）经扩展前缀仍可原子写 / 读 JSON / 加锁。"""
        deep = self.dir
        for _ in range(6):
            deep = deep / ('d' * 40)
        target = deep / 'history.json'
        self.assertGreater(len(str(target)), 260)
        io_deep = paths.extended_path(deep)
        io_deep.mkdir(parents=True, exist_ok=True)
        self.addCleanup(shutil.rmtree, _ext(deep), True)
        self.addCleanup(shutil.rmtree, _ext(self.dir / ('d' * 40)), True)

        atomic_write_text(target, '{"recent": []}')
        self.assertEqual(read_json_limited(target), {'recent': []})
        with file_lock(target, timeout=2.0):
            pass
        lock_file = paths.extended_path(target.with_name('.history.json.lock'))
        self.assertTrue(lock_file.exists())
        if pc.IS_WINDOWS:
            self.assertTrue(str(paths.extended_path(target)).startswith('\\\\?\\'))

    def test_extended_path_short_unchanged(self):
        short = self.dir / 'a.json'
        self.assertEqual(paths.extended_path(short), short)
        if not pc.IS_WINDOWS:
            long_path = self.dir / ('x' * 80) / ('y' * 80) / ('z' * 80) / 'a.json'
            self.assertEqual(paths.extended_path(long_path), long_path)

    @unittest.skipUnless(pc.IS_WINDOWS, 'Windows 扩展路径前缀')
    def test_extended_path_windows_prefix_and_unc(self):
        long_path = self.dir / ('x' * 80) / ('y' * 80) / ('z' * 80) / 'file.json'
        ext = paths.extended_path(long_path)
        self.assertTrue(str(ext).startswith('\\\\?\\'))
        self.assertTrue(str(ext).endswith('file.json'))
        unc = Path('\\\\server\\share\\' + 'q' * 240 + '\\file.json')
        ext_unc = paths.extended_path(unc)
        self.assertTrue(str(ext_unc).startswith('\\\\?\\UNC\\'))


# ---------------------------------------------------------------- file_lock

class FileLockReviewTests(_TempDirCase):
    def test_lock_file_created_next_to_target(self):
        target = self.dir / 'history.json'
        with file_lock(target):
            self.assertTrue((self.dir / '.history.json.lock').is_file())

    def test_second_thread_blocks_until_release(self):
        target = self.dir / 'presets.json'
        events = []

        def worker():
            with file_lock(target, timeout=5.0):
                events.append('acquired')

        with file_lock(target):
            thread = threading.Thread(target=worker)
            thread.start()
            time.sleep(0.15)
            self.assertEqual(events, [])
            self.assertTrue(thread.is_alive())
        thread.join(timeout=5.0)
        self.assertFalse(thread.is_alive())
        self.assertEqual(events, ['acquired'])

    def test_timeout_raises_timeout_error(self):
        target = self.dir / 'a.json'
        with file_lock(target):
            with self.assertRaises(TimeoutError):
                with file_lock(target, timeout=0.05):
                    pass

    def test_lock_released_after_exception(self):
        target = self.dir / 'a.json'
        with self.assertRaises(RuntimeError):
            with file_lock(target):
                raise RuntimeError('boom')
        with file_lock(target, timeout=0.2):
            pass

    def test_symlink_lock_file_rejected(self):
        target = self.dir / 'a.json'
        outside = self.dir / 'outside.txt'
        outside.write_text('keep', encoding='utf-8')
        lock_file = self.dir / '.a.json.lock'
        try:
            lock_file.symlink_to(outside)
        except (OSError, NotImplementedError):
            self.skipTest('当前环境无法创建符号链接')
        with self.assertRaises(OSError):
            with file_lock(target, timeout=0.2):
                pass
        self.assertEqual(outside.read_text(encoding='utf-8'), 'keep')

    def test_cross_process_lock_excludes_other_process(self):
        """子进程持锁期间，父进程拿锁必须超时；子进程退出后锁自动释放。"""
        target = self.dir / 'shared.json'
        marker = self.dir / 'locked.marker'
        done = self.dir / 'done.marker'
        err_file = self.dir / 'child.err'
        script = (
            'import sys, time\n'
            'from pathlib import Path\n'
            'from core.atomic import file_lock\n'
            'target = Path(sys.argv[1]); marker = Path(sys.argv[2]); done = Path(sys.argv[3])\n'
            'with file_lock(target, timeout=10.0):\n'
            '    marker.write_text("locked", encoding="utf-8")\n'
            '    time.sleep(2.0)\n'
            'done.write_text("done", encoding="utf-8")\n'
        )
        env = dict(os.environ)
        env['PYTHONPATH'] = str(ROOT) + os.pathsep + env.get('PYTHONPATH', '')
        proc = None
        with open(err_file, 'wb') as err_handle:
            try:
                proc = subprocess.Popen(
                    [sys.executable, '-c', script, str(target), str(marker), str(done)],
                    cwd=str(ROOT), env=env, stdout=subprocess.DEVNULL,
                    stderr=err_handle, **pc.no_window_kwargs())
            except OSError as exc:
                self.skipTest(f'无法启动子进程: {exc}')
        try:
            deadline = time.monotonic() + 10.0
            while not marker.exists() and time.monotonic() < deadline:
                if proc.poll() is not None:
                    break
                time.sleep(0.02)
            if not marker.exists():
                self.fail('子进程未能持锁: ' + err_file.read_text(encoding='utf-8', errors='replace'))
            with self.assertRaises(TimeoutError):
                with file_lock(target, timeout=0.4):
                    pass
            proc.wait(timeout=10.0)
        finally:
            if proc is not None and proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5.0)
        self.assertEqual(proc.returncode, 0)
        self.assertTrue(done.exists())
        with file_lock(target, timeout=1.0):
            pass


# ---------------------------------------------------------------- history

class HistoryReviewTests(_TempDirCase):
    def _manager(self, max_history: int = 5) -> HistoryManager:
        mgr = HistoryManager()
        mgr.history_dir = self.dir / 'history'
        mgr.history_file = mgr.history_dir / 'history.json'
        mgr.max_history = max_history
        return mgr

    def test_load_history_truncated_to_max_history(self):
        mgr = self._manager(max_history=5)
        mgr.history_dir.mkdir(parents=True, exist_ok=True)
        records = [{'file': f'f{i}.mp4', 'format': 'mp4'} for i in range(12)]
        mgr.history_file.write_text(json.dumps({'recent': records}), encoding='utf-8')
        loaded = mgr.load_history()
        self.assertEqual(len(loaded), 5)
        self.assertEqual(loaded[0]['file'], 'f0.mp4')
        self.assertEqual(len(mgr.get_recent(10)), 5)

    def test_load_history_caps_file_entries(self):
        mgr = self._manager(max_history=5000)   # 绕过 max_history 截断以验证文件条目上限
        mgr.history_dir.mkdir(parents=True, exist_ok=True)
        records = [{'file': f'f{i}.mp4'} for i in range(MAX_HISTORY_FILE_RECORDS + 25)]
        mgr.history_file.write_text(json.dumps({'recent': records}), encoding='utf-8')
        self.assertEqual(len(mgr.load_history()), MAX_HISTORY_FILE_RECORDS)

    def test_trim_drops_entries_beyond_file_cap(self):
        mgr = self._manager(max_history=1000)
        mgr.history_dir.mkdir(parents=True, exist_ok=True)
        records = [{'file': f'f{i}.mp4'} for i in range(MAX_HISTORY_FILE_RECORDS + 5)]
        mgr.history_file.write_text(json.dumps({'recent': records}), encoding='utf-8')
        self.assertEqual(mgr.set_max_records(MAX_HISTORY_FILE_RECORDS), 5)
        stored = json.loads(mgr.history_file.read_text(encoding='utf-8'))
        self.assertEqual(len(stored['recent']), MAX_HISTORY_FILE_RECORDS)
        self.assertEqual(len(mgr.load_history()), MAX_HISTORY_FILE_RECORDS)

    def test_oversized_history_file_falls_back_and_self_heals(self):
        mgr = self._manager()
        mgr.history_dir.mkdir(parents=True, exist_ok=True)
        mgr.history_file.write_bytes(
            b'{"recent": []}' + b' ' * (MAX_JSON_FILE_BYTES + 1))
        self.assertEqual(mgr.load_history(), [])
        mgr.add_record('ok.mp4', 'mp4', ConvertOptions(), 'ok_out.mp4')
        self.assertLess(mgr.history_file.stat().st_size, MAX_JSON_FILE_BYTES)
        records = mgr.load_history()
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]['file'], 'ok.mp4')

    def test_nan_and_infinity_rejected(self):
        mgr = self._manager()
        mgr.history_dir.mkdir(parents=True, exist_ok=True)
        for literal in ('NaN', 'Infinity', '-Infinity'):
            mgr.history_file.write_text(
                '{"recent": [{"file": "a.mp4", "options": {"quality": %s}}]}' % literal,
                encoding='utf-8')
            self.assertEqual(mgr.load_history(), [], literal)
        mgr.add_record('ok.mp4', 'mp4', ConvertOptions(), '')
        self.assertEqual(len(mgr.load_history()), 1)

    def test_deep_nesting_rejected(self):
        mgr = self._manager()
        mgr.history_dir.mkdir(parents=True, exist_ok=True)
        mgr.history_file.write_text('[' * 4000 + ']' * 4000, encoding='utf-8')
        self.assertEqual(mgr.load_history(), [])
        mgr.history_file.write_text(
            '{"recent": [' + '[' * 100 + ']' * 100 + ']}', encoding='utf-8')
        self.assertEqual(mgr.load_history(), [])
        # 正常历史仍可写
        mgr.add_record('ok.mp4', 'mp4', ConvertOptions(), '')
        self.assertEqual(len(mgr.load_history()), 1)

    def test_add_record_waits_for_file_lock(self):
        mgr = self._manager()
        mgr.history_dir.mkdir(parents=True, exist_ok=True)
        errors = []

        def worker():
            try:
                mgr.add_record('locked.mp4', 'mp4', ConvertOptions(), 'out.mp4')
            except Exception as exc:      # noqa: BLE001 - 测试收集线程异常
                errors.append(exc)

        with file_lock(mgr.history_file):
            thread = threading.Thread(target=worker)
            thread.start()
            time.sleep(0.15)
            self.assertTrue(thread.is_alive())
        thread.join(timeout=5.0)
        self.assertEqual(errors, [])
        self.assertEqual([r['file'] for r in mgr.load_history()], ['locked.mp4'])

    def test_two_managers_concurrent_add_no_lost_update(self):
        mgr_a = self._manager(max_history=100)
        mgr_b = self._manager(max_history=100)
        mgr_a.history_dir.mkdir(parents=True, exist_ok=True)
        errors = []

        def add(mgr, prefix):
            try:
                for i in range(10):
                    mgr.add_record(f'{prefix}{i}.mp4', 'mp4',
                                   ConvertOptions(quality=i), '')
            except Exception as exc:      # noqa: BLE001
                errors.append(exc)

        threads = [
            threading.Thread(target=add, args=(mgr, prefix))
            for mgr, prefix in ((mgr_a, 'a'), (mgr_b, 'b'), (mgr_a, 'c'), (mgr_b, 'd'))
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=30.0)
        self.assertEqual(errors, [])
        files = {r['file'] for r in mgr_a.load_history()}
        self.assertEqual(len(files), 40)

    def test_lock_timeout_propagates_as_oserror(self):
        mgr = self._manager()
        mgr.history_dir.mkdir(parents=True, exist_ok=True)
        with patch.object(atomic, 'FILE_LOCK_TIMEOUT', 0.1):
            with file_lock(mgr.history_file):
                with self.assertRaises(OSError):
                    mgr.add_record('x.mp4', 'mp4', ConvertOptions(), '')


# ---------------------------------------------------------------- presets

class PresetsReviewTests(_TempDirCase):
    def setUp(self):
        super().setUp()
        self.path = self.dir / 'presets.json'

    def test_oversized_file_returns_empty(self):
        self.path.write_bytes(b'{"presets": []}' + b' ' * (MAX_JSON_FILE_BYTES + 1))
        self.assertEqual(presets.load_presets(self.path), [])

    def test_nan_rejected(self):
        self.path.write_text(
            '{"presets": [{"name": "x", "options": {"quality": NaN}}]}',
            encoding='utf-8')
        self.assertEqual(presets.load_presets(self.path), [])

    def test_deep_nesting_rejected(self):
        self.path.write_text(
            '{"presets": [' + '[' * 200 + ']' * 200 + ']}', encoding='utf-8')
        self.assertEqual(presets.load_presets(self.path), [])

    def test_entry_cap(self):
        raw = {'presets': [
            {'name': f'p{i}', 'media_type': 'video', 'options': {'quality': 20}}
            for i in range(presets.MAX_PRESETS + 7)
        ]}
        self.path.write_text(json.dumps(raw), encoding='utf-8')
        self.assertEqual(len(presets.load_presets(self.path)), presets.MAX_PRESETS)

    def test_import_rejects_oversized_nan_and_deep(self):
        big = self.dir / 'big.json'
        big.write_bytes(b'[]' + b' ' * (MAX_JSON_FILE_BYTES + 1))
        with self.assertRaises(ValueError):
            presets.import_presets(big, path=self.path)
        nan = self.dir / 'nan.json'
        nan.write_text('[{"name": "x", "options": {"quality": NaN}}]', encoding='utf-8')
        with self.assertRaises(ValueError):
            presets.import_presets(nan, path=self.path)
        deep = self.dir / 'deep.json'
        deep.write_text('[' * 4000 + ']' * 4000, encoding='utf-8')
        with self.assertRaises(ValueError):
            presets.import_presets(deep, path=self.path)

    def test_import_entry_cap(self):
        source = self.dir / 'many.json'
        items = [
            {'name': f'i{i}', 'media_type': 'video', 'options': {'quality': 20}}
            for i in range(presets.MAX_PRESETS + 5)
        ]
        source.write_text(json.dumps(items), encoding='utf-8')
        imported, skipped = presets.import_presets(source, path=self.path)
        self.assertEqual(imported, presets.MAX_PRESETS)
        self.assertEqual(skipped, 5)
        self.assertEqual(len(presets.load_presets(self.path)), presets.MAX_PRESETS)

    def test_save_preset_waits_for_lock(self):
        errors = []

        def worker():
            try:
                presets.save_preset('locked', 'video', {'quality': 20}, path=self.path)
            except Exception as exc:      # noqa: BLE001
                errors.append(exc)

        with file_lock(self.path):
            thread = threading.Thread(target=worker)
            thread.start()
            time.sleep(0.15)
            self.assertTrue(thread.is_alive())
        thread.join(timeout=5.0)
        self.assertEqual(errors, [])
        self.assertEqual([p['name'] for p in presets.load_presets(self.path)],
                         ['locked'])

    def test_concurrent_save_preset_no_lost_update(self):
        count = 8
        per_thread = 5
        errors = []
        barrier = threading.Barrier(count)

        def worker(tid):
            try:
                barrier.wait(timeout=5.0)
                for i in range(per_thread):
                    presets.save_preset(
                        f't{tid}-{i}', 'video', {'quality': 20}, path=self.path)
            except Exception as exc:      # noqa: BLE001
                errors.append(exc)

        threads = [threading.Thread(target=worker, args=(t,)) for t in range(count)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=30.0)
        self.assertEqual(errors, [])
        loaded = presets.load_presets(self.path)
        self.assertEqual(len(loaded), count * per_thread)
        self.assertEqual(
            {p['name'] for p in loaded},
            {f't{t}-{i}' for t in range(count) for i in range(per_thread)})

    def test_delete_preset_waits_for_lock(self):
        presets.save_preset('a', 'video', {}, path=self.path)
        presets.save_preset('b', 'video', {}, path=self.path)
        thread = threading.Thread(
            target=lambda: presets.delete_preset('a', path=self.path))
        with file_lock(self.path):
            thread.start()
            time.sleep(0.15)
            self.assertTrue(thread.is_alive())
        thread.join(timeout=5.0)
        self.assertEqual([p['name'] for p in presets.load_presets(self.path)], ['b'])

    def test_export_and_import_leave_no_lock_next_to_user_files(self):
        presets.save_preset('a', 'video', {'quality': 20}, path=self.path)
        dest = self.dir / 'exported.json'
        presets.export_presets(dest, path=self.path)
        self.assertTrue(dest.is_file())
        self.assertFalse((self.dir / '.exported.json.lock').exists(),
                         '导出不得在用户目标目录旁留下 .lock 隐藏文件')
        library = self.dir / 'library.json'
        imported, skipped = presets.import_presets(dest, path=library)
        self.assertEqual((imported, skipped), (1, 0))
        self.assertFalse((self.dir / '.exported.json.lock').exists())
        self.assertTrue((self.dir / '.library.json.lock').exists(),
                        '库文件读-改-写仍应使用锁')

    def test_lock_timeout_raises_oserror(self):
        with patch.object(atomic, 'FILE_LOCK_TIMEOUT', 0.1):
            with file_lock(self.path):
                with self.assertRaises(OSError):
                    presets.save_preset('x', 'video', {}, path=self.path)


# ---------------------------------------------------------------- app_settings

class AppSettingsReviewTests(_TempDirCase):
    def setUp(self):
        super().setUp()
        self.path = self.dir / 'settings.json'

    def test_two_instances_changes_are_merged(self):
        first = AppSettings.load(self.path)
        second = AppSettings.load(self.path)
        first.set_motion_mode('off')
        second.set_preview_quality('smooth')
        second.set_history_limit(50)
        loaded = AppSettings.load(self.path)
        self.assertEqual(loaded.motion_mode, 'off')
        self.assertEqual(loaded.preview_quality, 'smooth')
        self.assertEqual(loaded.history_limit, 50)
        # 保存后本实例内存与磁盘一致（避免下次保存把旧值再覆盖回去）
        self.assertEqual(second.motion_mode, 'off')
        # first 仍持有旧内存快照；它再次保存时未改动的 preview_quality 不能覆盖
        # 磁盘上第二次写入的 smooth
        first.close_to_tray = False
        first.save()
        reloaded = AppSettings.load(self.path)
        self.assertFalse(reloaded.close_to_tray)
        self.assertEqual(reloaded.preview_quality, 'smooth')
        self.assertEqual(reloaded.motion_mode, 'off')

    def test_set_background_merges_with_stale_instance(self):
        first = AppSettings.load(self.path)
        second = AppSettings.load(self.path)
        first.set_motion_mode('off')
        second.set_background(
            enabled=True, image=str(self.dir / 'wall.jpg'), opacity=61,
            fit='contain')
        loaded = AppSettings.load(self.path)
        self.assertEqual(loaded.motion_mode, 'off')
        self.assertTrue(loaded.background_enabled)
        self.assertEqual(loaded.background_opacity, 61)
        self.assertEqual(loaded.background_fit, 'contain')
        self.assertEqual(loaded.background_image, str(self.dir / 'wall.jpg'))

    def test_direct_attribute_save_merges(self):
        first = AppSettings.load(self.path)
        second = AppSettings.load(self.path)
        second.set_preview_quality('original')
        first.close_to_tray = False
        first.save()
        loaded = AppSettings.load(self.path)
        self.assertFalse(loaded.close_to_tray)
        self.assertEqual(loaded.preview_quality, 'original')

    def test_default_output_dir_validated_on_load_and_set(self):
        valid = self.dir / 'output'
        valid.mkdir()
        self.path.write_text(
            json.dumps({'default_output_dir': str(valid)}), encoding='utf-8')
        loaded = AppSettings.load(self.path)
        self.assertEqual(loaded.default_output_dir, validate_output_dir(str(valid)))
        bad_paths = ['../escape', 'a/../../b']
        if pc.IS_WINDOWS:
            bad_paths.append(r'..\escape')
        for bad in bad_paths:
            self.path.write_text(
                json.dumps({'default_output_dir': bad}), encoding='utf-8')
            self.assertEqual(
                AppSettings.load(self.path).default_output_dir, '', bad)
        settings = AppSettings.load(self.path)
        settings.set_default_output_dir('../escape')
        self.assertEqual(settings.default_output_dir, '')
        self.assertEqual(AppSettings.load(self.path).default_output_dir, '')
        settings.set_default_output_dir('outputs')
        self.assertEqual(settings.default_output_dir, 'outputs')
        self.assertEqual(AppSettings.load(self.path).default_output_dir, 'outputs')

    def test_background_image_sanitized_but_absolute_preserved(self):
        existing = self.dir / 'wall.jpg'
        existing.write_bytes(b'file')
        missing = str(self.dir / 'missing.jpg')
        self.path.write_text(
            json.dumps({'background_image': str(existing)}), encoding='utf-8')
        self.assertEqual(
            AppSettings.load(self.path).background_image,
            os.path.normpath(str(existing)))
        self.path.write_text(
            json.dumps({'background_image': missing}), encoding='utf-8')
        self.assertEqual(AppSettings.load(self.path).background_image, missing)
        # 控制字符 / 过长 / 目录路径 → 清空
        self.path.write_text(
            json.dumps({'background_image': 'C:/wall\x00.jpg'}), encoding='utf-8')
        self.assertEqual(AppSettings.load(self.path).background_image, '')
        self.path.write_text(
            json.dumps({'background_image': 'x' * 5000}), encoding='utf-8')
        self.assertEqual(AppSettings.load(self.path).background_image, '')
        self.path.write_text(
            json.dumps({'background_image': str(self.dir)}), encoding='utf-8')
        self.assertEqual(AppSettings.load(self.path).background_image, '')

    def test_oversized_nonfinite_and_deep_settings_fall_back(self):
        self.path.write_bytes(
            b'{"close_to_tray": false}' + b' ' * (MAX_JSON_FILE_BYTES + 1))
        self.assertTrue(AppSettings.load(self.path).close_to_tray)
        self.path.write_text(
            '{"background_opacity": NaN, "history_limit": Infinity}',
            encoding='utf-8')
        loaded = AppSettings.load(self.path)
        self.assertEqual(loaded.background_opacity, 35)
        self.assertEqual(loaded.history_limit, 20)
        self.path.write_text(
            '{"background_opacity": ' + '[' * 200 + ']' * 200 + '}',
            encoding='utf-8')
        self.assertEqual(AppSettings.load(self.path).background_opacity, 35)
        # 写回自愈：后续 setter 会把损坏文件重写为合法小文件
        settings = AppSettings.load(self.path)
        settings.set_motion_mode('off')
        self.assertLess(self.path.stat().st_size, MAX_JSON_FILE_BYTES)
        self.assertEqual(AppSettings.load(self.path).motion_mode, 'off')

    def test_setter_waits_for_file_lock(self):
        settings = AppSettings.load(self.path)
        errors = []

        def worker():
            try:
                settings.set_motion_mode('off')
            except Exception as exc:      # noqa: BLE001
                errors.append(exc)

        with file_lock(self.path):
            thread = threading.Thread(target=worker)
            thread.start()
            time.sleep(0.15)
            self.assertTrue(thread.is_alive())
        thread.join(timeout=5.0)
        self.assertEqual(errors, [])
        self.assertEqual(AppSettings.load(self.path).motion_mode, 'off')

    def test_lock_timeout_does_not_raise(self):
        settings = AppSettings.load(self.path)
        with patch.object(atomic, 'FILE_LOCK_TIMEOUT', 0.1):
            with file_lock(self.path):
                settings.set_motion_mode('off')   # 只告警，不抛异常
        self.assertFalse(self.path.exists())
        self.assertEqual(settings.motion_mode, 'off')

    def test_save_failure_with_corrupt_file_self_heals(self):
        self.path.write_text('{ not json', encoding='utf-8')
        settings = AppSettings.load(self.path)
        settings.set_preview_quality('smooth')
        reloaded = AppSettings.load(self.path)
        self.assertEqual(reloaded.preview_quality, 'smooth')
        self.assertTrue(reloaded.close_to_tray)


# ---------------------------------------------------------------- paths 辅助

class PathsHelpersReviewTests(_TempDirCase):
    def test_is_within_directory(self):
        root = self.dir / 'tmp'
        inside = root / 'subs' / 'a.srt'
        inside.parent.mkdir(parents=True)
        inside.write_text('x', encoding='utf-8')
        sibling = self.dir / 'tmp-other' / 'a.srt'
        sibling.parent.mkdir(parents=True)
        sibling.write_text('x', encoding='utf-8')
        self.assertTrue(paths.is_within_directory(inside, root))
        self.assertTrue(paths.is_within_directory(root, root))
        self.assertFalse(paths.is_within_directory(sibling, root))
        self.assertFalse(paths.is_within_directory(self.dir / 'missing', root))
        outside = self.dir / 'outside'
        outside.mkdir()
        try:
            link = root / 'link'
            link.symlink_to(outside, target_is_directory=True)
        except (OSError, NotImplementedError):
            pass
        else:
            self.assertFalse(paths.is_within_directory(link, root))

    # ── cleanup_stale_tmp（paths 层通用辅助；启动接线由 editor 域 cleanup_stale 负责） ──
    def _fixture(self) -> Path:
        root = self.dir / 'tmp'
        (root / 'subs').mkdir(parents=True)
        (root / 'sprites').mkdir(parents=True)
        (root / 'other').mkdir(parents=True)
        return root

    @staticmethod
    def _set_age(target: Path, age_seconds: float, now: float) -> None:
        stamp = now - age_seconds
        os.utime(target, (stamp, stamp))

    def test_cleanup_removes_only_old_whitelisted_entries(self):
        now = time.time()
        root = self._fixture()
        old_sub = root / 'subs' / 'old.srt'
        old_sub.write_text('old', encoding='utf-8')
        new_sub = root / 'subs' / 'new.srt'
        new_sub.write_text('new', encoding='utf-8')
        old_dir = root / 'sprites' / 'old'
        old_dir.mkdir()
        (old_dir / 'sprite.jpg').write_bytes(b'x')
        new_dir = root / 'sprites' / 'new'
        new_dir.mkdir()
        (new_dir / 'sprite.jpg').write_bytes(b'x')
        other_old = root / 'other' / 'keep.txt'
        other_old.write_text('keep', encoding='utf-8')
        for target, age in (
            (old_sub, 25 * 3600), (new_sub, 3600),
            (old_dir / 'sprite.jpg', 25 * 3600), (old_dir, 25 * 3600),
            (new_dir / 'sprite.jpg', 3600), (new_dir, 3600),
            (other_old, 25 * 3600),
        ):
            self._set_age(target, age, now)
        removed = paths.cleanup_stale_tmp(root, now=now)
        self.assertFalse(old_sub.exists())
        self.assertFalse(old_dir.exists())
        self.assertTrue(new_sub.exists())
        self.assertTrue((new_dir / 'sprite.jpg').exists())
        self.assertTrue(other_old.exists())
        self.assertEqual({p.name for p in removed}, {'old.srt', 'old'})
        self.assertTrue((root / 'subs').is_dir())
        self.assertTrue((root / 'sprites').is_dir())

    def test_cleanup_age_boundary_with_injected_now(self):
        root = self._fixture()
        target = root / 'subs' / 'boundary.srt'
        target.write_text('x', encoding='utf-8')
        stamp = 1_700_000_000.0
        os.utime(target, (stamp, stamp))
        # mtime == cutoff 视为超时；差 1 秒则保留
        removed = paths.cleanup_stale_tmp(root, now=stamp + 24 * 3600)
        self.assertEqual([p.resolve() for p in removed], [target.resolve()])
        target.write_text('y', encoding='utf-8')
        os.utime(target, (stamp, stamp))
        self.assertEqual(
            paths.cleanup_stale_tmp(root, now=stamp + 24 * 3600 - 1), [])
        self.assertTrue(target.exists())

    def test_cleanup_default_now_and_missing_dirs(self):
        root = self._fixture()
        target = root / 'subs' / 'old.srt'
        target.write_text('x', encoding='utf-8')
        self._set_age(target, 25 * 3600, time.time())
        removed = paths.cleanup_stale_tmp(root)
        self.assertEqual([p.resolve() for p in removed], [target.resolve()])
        self.assertEqual(paths.cleanup_stale_tmp(self.dir / 'missing'), [])
        self.assertEqual(paths.cleanup_stale_tmp(root), [])

    def test_cleanup_skips_symlinks_and_never_follows(self):
        now = time.time()
        root = self._fixture()
        outside_dir = self.dir / 'outside'
        outside_dir.mkdir()
        outside_file = outside_dir / 'keep.txt'
        outside_file.write_text('keep', encoding='utf-8')
        self._set_age(outside_file, 25 * 3600, now)
        self._set_age(outside_dir, 25 * 3600, now)
        try:
            link_file = root / 'subs' / 'link.srt'
            link_file.symlink_to(outside_file)
            link_dir = root / 'sprites' / 'link'
            link_dir.symlink_to(outside_dir, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest('当前环境无法创建符号链接')
        self._set_age(link_file, 25 * 3600, now)
        removed = paths.cleanup_stale_tmp(root, now=now)
        self.assertEqual(removed, [])
        self.assertTrue(outside_file.is_file())
        self.assertTrue(outside_dir.is_dir())
        self.assertTrue(link_file.is_symlink())
        self.assertTrue(link_dir.is_symlink())

    def test_cleanup_ignores_symlinked_subdir(self):
        now = time.time()
        root = self.dir / 'tmp'
        root.mkdir(parents=True)
        outside = self.dir / 'outside-subs'
        outside.mkdir()
        old = outside / 'old.srt'
        old.write_text('x', encoding='utf-8')
        self._set_age(old, 25 * 3600, now)
        try:
            (root / 'subs').symlink_to(outside, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest('当前环境无法创建符号链接')
        self.assertEqual(paths.cleanup_stale_tmp(root, now=now), [])
        self.assertTrue(old.is_file())

    def test_cleanup_nested_symlink_not_followed(self):
        now = time.time()
        root = self._fixture()
        outside = self.dir / 'outside-target'
        outside.mkdir()
        outside_file = outside / 'keep.txt'
        outside_file.write_text('keep', encoding='utf-8')
        self._set_age(outside_file, 25 * 3600, now)
        old_dir = root / 'sprites' / 'old'
        old_dir.mkdir()
        try:
            (old_dir / 'evil').symlink_to(outside, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest('当前环境无法创建符号链接')
        self._set_age(old_dir, 25 * 3600, now)
        removed = paths.cleanup_stale_tmp(root, now=now)
        self.assertFalse(old_dir.exists())
        self.assertTrue(outside_file.is_file(), '不得跟随目录内符号链接删除外部文件')
        self.assertTrue(outside.is_dir())
        self.assertEqual([p.name for p in removed], ['old'])

    @unittest.skipUnless(pc.IS_WINDOWS, 'NTFS 联接点')
    def test_cleanup_skips_ntfs_junction(self):
        try:
            import _winapi  # type: ignore
        except ImportError:
            self.skipTest('当前环境无 _winapi')
        create_junction = getattr(_winapi, 'CreateJunction', None)
        if create_junction is None:
            self.skipTest('当前 Python 无 _winapi.CreateJunction')
        now = time.time()
        root = self._fixture()
        outside = self.dir / 'outside-junction'
        outside.mkdir()
        outside_file = outside / 'keep.txt'
        outside_file.write_text('keep', encoding='utf-8')
        self._set_age(outside_file, 25 * 3600, now)
        self._set_age(outside, 25 * 3600, now)
        junction = root / 'sprites' / 'evil-junction'
        create_junction(str(outside), str(junction))
        self.addCleanup(
            lambda: os.rmdir(junction) if junction.exists() else None)
        removed = paths.cleanup_stale_tmp(root, now=now)
        self.assertEqual(removed, [])
        self.assertTrue(outside_file.is_file())
        self.assertTrue(junction.exists())


if __name__ == '__main__':
    unittest.main()
