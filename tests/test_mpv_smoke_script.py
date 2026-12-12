"""``scripts/mpv_smoke.py`` 的契约测试。

CI 上没有 libmpv 时脚本必须优雅 SKIP（退出码 0），不能把「没装运行库」
当成失败——这正是剪辑页的降级语义。真实播放路径由维护者在本地/可选
CI 用 ``MC_MPV_LIB_DIR`` 触发（本机 tmp/mpv-research/libmpv 已验证）。
"""
import os
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).parent.parent
SCRIPT = ROOT / 'scripts' / 'mpv_smoke.py'


class TestMpvSmokeScript(unittest.TestCase):

    def _run(self, *args, env_extra=None):
        env = dict(os.environ)
        env.pop('MC_MPV_LIB_DIR', None)
        env['QT_QPA_PLATFORM'] = 'offscreen'
        if env_extra:
            env.update(env_extra)
        return subprocess.run(
            [sys.executable, str(SCRIPT), *args],
            capture_output=True, text=True, cwd=str(ROOT), timeout=180,
            env=env)

    def test_check_mode_is_graceful_without_library(self):
        proc = self._run('--check')
        self.assertEqual(proc.returncode, 0, proc.stderr)
        output = proc.stdout + proc.stderr
        self.assertTrue('PASS' in output or 'SKIP' in output, output)
        self.assertNotIn('FAIL', output, output)

    def test_missing_lib_dir_does_not_crash(self):
        proc = self._run('--check', '--lib-dir', str(ROOT / 'no-such-libmpv'))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn('libmpv 目录不存在', proc.stdout)

    def test_script_uses_process_local_path_only(self):
        source = SCRIPT.read_text(encoding='utf-8')
        # 运行库目录只进当前进程 PATH（子进程生命周期），不允许写系统环境
        self.assertIn("os.environ['PATH'] =", source)
        self.assertNotIn('setx', source.lower())
        self.assertNotIn('winreg', source.lower())


if __name__ == '__main__':
    unittest.main()