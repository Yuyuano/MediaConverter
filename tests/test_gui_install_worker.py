#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""GUI winget 安装线程（gui.workers.install_ffmpeg_worker）测试

不真的执行 winget：把 ``core.ffmpeg_setup.install_ffmpeg_via_winget`` 替换掉，
只验证线程信号与异常兜底。
"""

import os
import unittest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PyQt6.QtWidgets import QApplication  # noqa: E402

from gui.workers.install_ffmpeg_worker import InstallFFmpegWorker  # noqa: E402


class TestInstallFFmpegWorker(unittest.TestCase):
    """线程包装只负责转发日志与结果"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def _run_worker(self, worker: InstallFFmpegWorker):
        """同步执行 run()（不启动事件循环，直接验证信号发射）"""
        logs = []
        results = []
        worker.log.connect(logs.append)
        worker.done.connect(results.append)
        worker.run()
        return logs, results

    def test_success(self):
        worker = InstallFFmpegWorker()
        from unittest.mock import patch
        with patch('core.ffmpeg_setup.install_ffmpeg_via_winget',
                   side_effect=lambda on_log=None, cancel=None:
                   (on_log and on_log('installed'), True)[1]) as install:
            logs, results = self._run_worker(worker)
        self.assertEqual(results, [True])
        self.assertIn('installed', logs)
        # 取消事件必须传给 core（P2 updater #19 UI 侧接线）
        self.assertIsNotNone(install.call_args.kwargs.get('cancel'))

    def test_cancel_marks_worker_cancelled(self):
        """取消后 done(False) 且 was_cancelled=True，MainWindow 不弹「安装失败」。"""
        worker = InstallFFmpegWorker()
        from unittest.mock import patch

        def fake_install(on_log=None, cancel=None):
            self.assertIsNotNone(cancel)
            worker.cancel()
            return False

        with patch('core.ffmpeg_setup.install_ffmpeg_via_winget',
                   side_effect=fake_install):
            _logs, results = self._run_worker(worker)
        self.assertEqual(results, [False])
        self.assertTrue(worker.was_cancelled)

    def test_failure_returncode(self):
        from unittest.mock import patch
        worker = InstallFFmpegWorker()
        with patch('core.ffmpeg_setup.install_ffmpeg_via_winget', return_value=False):
            _logs, results = self._run_worker(worker)
        self.assertEqual(results, [False])

    def test_exception_is_caught(self):
        from unittest.mock import patch
        worker = InstallFFmpegWorker()
        with patch('core.ffmpeg_setup.install_ffmpeg_via_winget',
                   side_effect=RuntimeError('boom')):
            _logs, results = self._run_worker(worker)
        self.assertEqual(results, [False])


if __name__ == '__main__':
    unittest.main()
