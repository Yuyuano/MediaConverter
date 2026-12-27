"""GUI 关于 / 更新窗口与后台 worker 的离屏测试。

不发起真实网络请求、不下载真实文件；设置文件写入测试自建临时目录。
"""
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).parent))

from PyQt6.QtWidgets import QApplication

from core import updater
from core.constants import APP_REPO_URL, APP_VERSION
from gui.dialogs.about_dialog import AboutDialog
from gui.dialogs.update_dialog import UpdateDialog
from gui.widgets.sidebar import Sidebar
from gui.workers.update_worker import UpdateCacheWorker, UpdateCheckWorker, UpdateDownloadWorker
from platform_fixtures import windows_platform  # noqa: E402


def _asset(name='MediaConverter-v9.9.9-full.zip', size=1024):
    return updater.ReleaseAsset(
        name=name,
        url=f'https://github.com/Yuyuano/MediaConverter/releases/download/v9.9.9/{name}',
        size=size)


def _result(version='9.9.9', assets=None, current=APP_VERSION):
    latest = updater.ReleaseInfo(
        version=version,
        tag=f'v{version}',
        title=f'MediaConverter v{version}',
        notes='## 更新内容\n- 新增自动更新\n- 修复若干问题',
        page_url='https://github.com/Yuyuano/MediaConverter/releases/tag/v9.9.9',
        published_at='2026-12-06T10:00:00Z',
        assets=tuple(assets) if assets is not None else (_asset(),),
    )
    return updater.UpdateCheckResult(True, current, latest=latest)


class _GuiTestBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)
        self.settings = updater.UpdateSettings.load(self.dir / 'update.json')
        self.build = updater.BuildInfo(
            ui='gui', variant='full', frozen=True, installed=False,
            program_dir=self.dir / 'MediaConverter',
            exe_path=self.dir / 'MediaConverter' / 'MediaConverter.exe')


class TestAboutDialog(_GuiTestBase):
    def _dialog(self, **kwargs):
        kwargs.setdefault('settings', self.settings)
        kwargs.setdefault('build_info', self.build)
        dialog = AboutDialog(**kwargs)
        self.addCleanup(dialog.deleteLater)
        return dialog

    def test_shows_version_author_and_repo(self):
        dialog = self._dialog()
        self.assertIn(f"v{APP_VERSION}", dialog.subtitle_label.text())
        self.assertIn('便携版', dialog.subtitle_label.text())
        self.assertEqual(dialog.author_value.text(), '遇缘')
        self.assertEqual(dialog.repo_value.text(), APP_REPO_URL)
        self.assertIn('GPLv3', dialog.license_value.text())

    def test_source_build_label(self):
        build = updater.BuildInfo(
            ui='gui', variant='source', frozen=False, installed=False,
            program_dir=self.dir, exe_path=None)
        dialog = self._dialog(build_info=build)
        self.assertIn('源码运行', dialog.subtitle_label.text())

    def test_settings_toggle_persists(self):
        # 自动更新开关只在 Windows 可用（POSIX runner 上会被置灰且不写盘）
        with windows_platform():
            dialog = self._dialog()
            dialog.chk_auto_check.setChecked(False)
            dialog.chk_browser.setChecked(True)
            self.assertFalse(dialog.chk_auto_download.isEnabled())
            loaded = updater.UpdateSettings.load(self.dir / 'update.json')
            self.assertFalse(loaded.auto_check)
            self.assertTrue(loaded.browser_on_update)
            # 关闭浏览器模式后自动下载恢复可编辑
            dialog.chk_browser.setChecked(False)
            self.assertTrue(dialog.chk_auto_download.isEnabled())

    def test_manual_check_result_shown(self):
        dialog = self._dialog()
        dialog._on_checked(_result())
        self.assertIn('发现新版本 v9.9.9', dialog.status_label.text())
        self.assertFalse(dialog.btn_view_update.isHidden())
        self.assertGreater(updater.UpdateSettings.load(
            self.dir / 'update.json').last_check, 0.0)

    def test_up_to_date_status(self):
        dialog = self._dialog()
        dialog._on_checked(_result(version=APP_VERSION))
        self.assertIn('已是最新版本', dialog.status_label.text())
        self.assertTrue(dialog.btn_view_update.isHidden())

    def test_check_error_status(self):
        dialog = self._dialog()
        dialog._on_checked(updater.UpdateCheckResult(
            False, APP_VERSION, error='网络不可用'))
        self.assertIn('检查失败', dialog.status_label.text())
        self.assertIn('网络不可用', dialog.status_label.text())
        # 失败的检查不写节流时间，下次启动仍会重试
        self.assertEqual(updater.UpdateSettings.load(
            self.dir / 'update.json').last_check, 0.0)

    def test_ignored_version_row_and_restore(self):
        self.settings.ignore_version('9.9.9')
        dialog = self._dialog()
        self.assertIn('已忽略 v9.9.9', dialog.ignored_label.text())
        self.assertFalse(dialog.ignored_row.isHidden())
        dialog.btn_restore.click()
        self.assertEqual(self.settings.ignored_version, '')
        self.assertTrue(dialog.ignored_row.isHidden())

    def test_view_update_emits_signal(self):
        dialog = self._dialog()
        captured = []
        dialog.update_details_requested.connect(captured.append)
        dialog._on_checked(_result())
        dialog.btn_view_update.click()
        self.assertEqual(len(captured), 1)
        self.assertTrue(captured[0].update_available)

    def test_tray_setting_moved_out_of_about(self):
        """「关闭到托盘」已挪到独立设置页，关于窗口不再重复提供。"""
        dialog = self._dialog()
        self.assertFalse(hasattr(dialog, 'chk_close_to_tray'))
        self.assertFalse(hasattr(dialog, 'tray_setting_changed'))


class TestUpdateDialog(_GuiTestBase):
    def _dialog(self, result=None, **kwargs):
        kwargs.setdefault('settings', self.settings)
        kwargs.setdefault('build_info', self.build)
        self.settings.auto_download = False
        dialog = UpdateDialog(result or _result(), **kwargs)
        self.addCleanup(dialog.deleteLater)
        return dialog

    def test_shows_version_notes_and_package(self):
        # 更新包选择 / 按钮文案按 Windows 行为断言
        with windows_platform():
            dialog = self._dialog()
            self.assertIn('发现新版本 v9.9.9', dialog.title_label.text())
            self.assertIn('自动更新', dialog.notes_edit.toPlainText())
            self.assertEqual(dialog.btn_apply.text(), '下载并更新')

    def test_later_requested(self):
        dialog = self._dialog()
        captured = []
        dialog.later_requested.connect(lambda: captured.append(True))
        dialog._on_later()
        self.assertEqual(captured, [True])
        self.assertTrue(dialog._decided)

    def test_never_writes_ignored_version(self):
        dialog = self._dialog()
        captured = []
        dialog.never_requested.connect(captured.append)
        dialog._on_never()
        self.assertEqual(captured, ['9.9.9'])
        self.assertEqual(self.settings.ignored_version, '9.9.9')
        loaded = updater.UpdateSettings.load(self.dir / 'update.json')
        self.assertTrue(loaded.is_ignored('9.9.9'))

    def test_browser_mode_opens_release_page(self):
        with windows_platform():
            self.settings.browser_on_update = True
            dialog = self._dialog()
            self.assertEqual(dialog.btn_apply.text(), '打开下载页')
            with patch.object(updater, 'open_url', return_value=True) as mocked:
                dialog._on_apply()
            mocked.assert_called_once()
            self.assertIn('浏览器', dialog.status_label.text())

    def test_source_build_opens_release_page(self):
        build = updater.BuildInfo(
            ui='gui', variant='source', frozen=False, installed=False,
            program_dir=self.dir, exe_path=None)
        dialog = self._dialog(build_info=build)
        with patch.object(updater, 'open_url', return_value=True) as mocked:
            dialog._on_apply()
        mocked.assert_called_once()

    def test_no_matching_asset_opens_page(self):
        # 便携版 + 只有 setup.exe → 没有匹配的更新包
        result = _result(assets=[_asset('MediaConverter-v9.9.9-full-setup.exe')])
        dialog = self._dialog(result=result)
        with patch.object(updater, 'open_url', return_value=True) as mocked:
            dialog._on_apply()
        mocked.assert_called_once()

    def test_apply_emits_package(self):
        with windows_platform():
            dialog = self._dialog()
            package = self.dir / 'MediaConverter-v9.9.9-full.zip'
            package.write_bytes(b'zip')
            dialog._package_path = package
            dialog._refresh_actions()
            captured = []
            dialog.apply_requested.connect(captured.append)
            dialog._on_apply()
            self.assertEqual(captured, [str(package)])
            self.assertTrue(dialog._applying)

    def test_download_progress_and_success(self):
        with windows_platform():
            dialog = self._dialog()
            dialog._on_progress(512, 1024)
            self.assertEqual(dialog.progress.maximum(), 1024)
            self.assertEqual(dialog.progress.value(), 512)
            self.assertIn('50%', dialog.status_label.text())

            package = self.dir / 'MediaConverter-v9.9.9-full.zip'
            package.write_bytes(b'zip')
            digest = updater.file_sha256(package)
            dialog._on_downloaded(str(package), digest)
            self.assertEqual(self.settings.downloaded_sha256, digest)
            self.assertIn('更新包已就绪', dialog.status_label.text())
            self.assertEqual(dialog.btn_apply.text(), '立即更新')
            self.assertTrue(dialog.btn_apply.isEnabled())

    def test_on_downloaded_uses_worker_sha256_without_ui_thread_hashing(self):
        """F-005：下载完成槽必须直接使用 worker 回传的 SHA256，不在 UI 线程整包哈希。"""
        with windows_platform():
            dialog = self._dialog()
            package = self.dir / 'MediaConverter-v9.9.9-full.zip'
            package.write_bytes(b'zip')
            digest = 'a' * 64
            seen = []
            with patch.object(updater, 'file_sha256',
                              side_effect=lambda *a, **kw: seen.append(a)):
                dialog._on_downloaded(str(package), digest)
            self.assertEqual(seen, [], 'UI 线程不得计算更新包整文件 SHA256')
            self.assertEqual(self.settings.downloaded_sha256, digest)
            loaded = updater.UpdateSettings.load(self.dir / 'update.json')
            self.assertEqual(loaded.downloaded_sha256, digest)
            self.assertEqual(dialog.btn_apply.text(), '立即更新')

    def test_download_failed_status(self):
        dialog = self._dialog()
        dialog._on_download_failed('网络不可用')
        self.assertIn('网络不可用', dialog.status_label.text())
        self.assertEqual(dialog.btn_apply.text(), '重试下载')
        self.assertTrue(dialog.btn_apply.isEnabled())

    def test_existing_download_reused(self):
        with windows_platform():
            package = self.dir / 'MediaConverter-v9.9.9-full.zip'
            package.write_bytes(b'zip')
            self.settings.remember_download('9.9.9', package)
            dialog = self._dialog()
            dialog._maybe_auto_download()
            cache_worker = dialog._cache_worker
            self.assertIsNotNone(cache_worker)
            cache_worker.wait(3000)
            # 等 cached / finished 信号投递
            for _ in range(20):
                QApplication.processEvents()
                if dialog._package_path is not None:
                    break
            self.assertEqual(dialog._package_path, package)
            self.assertEqual(dialog.btn_apply.text(), '立即更新')

    def test_apply_failure_resets_buttons(self):
        dialog = self._dialog()
        dialog._applying = True
        dialog._decided = True
        dialog.reset_after_apply_failure('更新包不存在')
        self.assertFalse(dialog._applying)
        self.assertIn('更新包不存在', dialog.status_label.text())
        self.assertTrue(dialog.btn_later.isEnabled())


class TestNonWindowsDialogs(_GuiTestBase):
    """非 Windows 平台 UI 降级：自动项置灰、隐藏「立即更新」、保留手动入口。"""

    @staticmethod
    def _unsupported():
        return patch.object(updater, 'auto_update_supported', return_value=False)

    def _about(self):
        dialog = AboutDialog(settings=self.settings, build_info=self.build)
        self.addCleanup(dialog.deleteLater)
        return dialog

    def _update(self, result=None):
        self.settings.auto_download = False
        dialog = UpdateDialog(result or _result(), settings=self.settings,
                              build_info=self.build)
        self.addCleanup(dialog.deleteLater)
        return dialog

    def test_about_dialog_disables_auto_update_settings(self):
        with self._unsupported(), \
                patch('core.platform_compat.current_platform', return_value='linux'):
            dialog = self._about()
            checkboxes = (dialog.chk_auto_check, dialog.chk_auto_download,
                          dialog.chk_browser)
            for chk in checkboxes:
                self.assertFalse(chk.isEnabled())
                self.assertIn('手动下载更新包', chk.toolTip())
            self.assertFalse(dialog.platform_hint.isHidden())
            self.assertIn('手动下载', dialog.platform_hint.text())
            self.assertIn('Linux', dialog.platform_hint.text())
            # 手动入口必须保留
            self.assertTrue(dialog.btn_check.isEnabled())
            self.assertTrue(dialog.btn_releases.isEnabled())
            self.assertEqual(dialog.btn_releases.text(), '打开下载页')

    def test_about_dialog_build_text_includes_platform(self):
        with self._unsupported(), \
                patch('core.platform_compat.current_platform', return_value='macos'):
            dialog = self._about()
            self.assertIn('便携版', dialog.subtitle_label.text())
            self.assertIn('macOS', dialog.subtitle_label.text())

    def test_about_dialog_degrade_does_not_touch_settings_file(self):
        with self._unsupported(), \
                patch('core.platform_compat.current_platform', return_value='linux'):
            self._about()
        # 降级只改控件，不把 auto_check / auto_download 写进设置文件
        self.assertFalse((self.dir / 'update.json').exists())

    def test_about_dialog_manual_check_still_works(self):
        with self._unsupported():
            dialog = self._about()
        dialog._on_checked(_result())
        self.assertIn('发现新版本 v9.9.9', dialog.status_label.text())
        self.assertFalse(dialog.btn_view_update.isHidden())
        captured = []
        dialog.update_details_requested.connect(captured.append)
        dialog.btn_view_update.click()
        self.assertEqual(len(captured), 1)
        self.assertTrue(captured[0].update_available)

    def test_update_dialog_only_page_and_close(self):
        with self._unsupported(), \
                patch('core.platform_compat.current_platform', return_value='linux'):
            dialog = self._update()
            self.assertIsNone(dialog._asset)
            self.assertTrue(dialog.btn_apply.isHidden())
            self.assertTrue(dialog.btn_never.isHidden())
            self.assertFalse(dialog.btn_page.isHidden())
            self.assertEqual(dialog.btn_page.text(), '打开 Release 页面')
            self.assertEqual(dialog.btn_later.text(), '关闭')
            self.assertIn('手动下载', dialog.status_label.text())

    def test_update_dialog_never_auto_downloads(self):
        with self._unsupported():
            dialog = self._update()
            dialog._maybe_auto_download()
        self.assertIsNone(dialog._download_worker)
        self.assertIn('手动下载', dialog.status_label.text())

    def test_update_dialog_apply_opens_page_instead(self):
        with self._unsupported(), \
                patch.object(updater, 'open_url', return_value=True) as opened:
            dialog = self._update()
            dialog._on_apply()
        opened.assert_called_once()
        self.assertTrue(dialog.btn_apply.isHidden())

    def test_update_dialog_shows_checksum_anchor(self):
        """非 Windows 手动下载路径也要展示可核对的 SHA256 锚点（P2 更新器 #23）"""
        digest = 'a' * 64
        result = _result(assets=[updater.ReleaseAsset(
            name='MediaConverter-v9.9.9-full.zip',
            url=('https://github.com/Yuyuano/MediaConverter/releases/download/'
                 'v9.9.9/MediaConverter-v9.9.9-full.zip'),
            size=1024, digest=f'sha256:{digest}')])
        with self._unsupported(), \
                patch('core.platform_compat.current_platform', return_value='linux'):
            dialog = self._update(result=result)
            self.assertIn('SHA256', dialog.status_label.text())
            self.assertIn(digest, dialog.status_label.text())
            with patch.object(updater, 'open_url', return_value=True):
                dialog._open_page()
            self.assertIn(digest, dialog.status_label.text())
            self.assertIn('下载页', dialog.status_label.text())


class TestUpdateWorkers(unittest.TestCase):
    def test_cache_worker_reports_miss(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = updater.UpdateSettings.load(Path(tmp) / 'update.json')
            worker = UpdateCacheWorker(settings, '9.9.9')
            missed = []
            worker.missed.connect(lambda: missed.append(True))
            worker.run()
        self.assertEqual(missed, [True])

    def test_check_worker_emits_result(self):
        result = _result()
        worker = UpdateCheckWorker()
        captured = []
        worker.checked.connect(captured.append)
        with patch.object(updater, 'check_for_update', return_value=result):
            worker.run()
        self.assertEqual(captured, [result])
        worker.deleteLater()

    def test_download_worker_success(self):
        # 下载器只支持 Windows；路径字符串按本机 Path 语义断言（Windows 为反斜杠）
        with tempfile.TemporaryDirectory() as tmp, windows_platform():
            target = Path(tmp) / 'update.zip'
            target.write_bytes(b'zip')
            digest = updater.file_sha256(target)
            worker = UpdateDownloadWorker(_asset())
            captured = []
            worker.downloaded.connect(lambda path, sha: captured.append((path, sha)))
            with patch.object(updater, 'download_update', return_value=target):
                worker.run()
            self.assertEqual(captured, [(str(target), digest)])
            worker.deleteLater()

    def test_download_worker_computes_sha256_off_caller_thread(self):
        """F-005：下载 worker 在后台线程计算整包 SHA256 并随 downloaded 信号回传。"""
        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as tmp, windows_platform():
            target = Path(tmp) / 'update.zip'
            target.write_bytes(b'payload')
            digest = updater.file_sha256(target)
            captured = []
            seen = []
            real_sha = updater.file_sha256

            def recording(path, *args, **kwargs):
                seen.append(threading.get_ident())
                return real_sha(path, *args, **kwargs)

            worker = UpdateDownloadWorker(_asset())
            worker.downloaded.connect(lambda path, sha: captured.append((path, sha)))
            with patch.object(updater, 'download_update', return_value=target), \
                    patch.object(updater, 'file_sha256', side_effect=recording):
                worker.start()
                self.assertTrue(worker.wait(5000), '下载 worker 应在超时前完成')
                app.processEvents()
            self.assertEqual(captured, [(str(target), digest)])
            self.assertTrue(seen, '下载完成必须计算 SHA256')
            self.assertTrue(all(tid != threading.get_ident() for tid in seen),
                            '更新包 SHA256 必须在后台线程计算')
            worker.deleteLater()

    def test_download_worker_failure(self):
        with windows_platform():
            worker = UpdateDownloadWorker(_asset())
            captured = []
            worker.failed.connect(captured.append)
            with patch.object(updater, 'download_update',
                              side_effect=updater.UpdateError('下载失败')):
                worker.run()
            self.assertEqual(captured, ['下载失败'])
            worker.deleteLater()

    def test_download_worker_cancelled(self):
        with windows_platform():
            worker = UpdateDownloadWorker(_asset())
            captured = []
            worker.cancelled.connect(lambda: captured.append(True))
            with patch.object(updater, 'download_update',
                              side_effect=updater.UpdateCancelled()):
                worker.run()
            self.assertEqual(captured, [True])
            worker.deleteLater()

    def test_download_worker_refuses_non_windows(self):
        worker = UpdateDownloadWorker(_asset())
        captured = []
        worker.failed.connect(captured.append)
        with patch.object(updater, 'auto_update_supported', return_value=False), \
                patch.object(updater, 'download_update') as download:
            worker.run()
        self.assertEqual(captured, [updater.AUTO_UPDATE_UNSUPPORTED_MESSAGE])
        download.assert_not_called()
        worker.deleteLater()


class TestDialogCloseLifecycle(_GuiTestBase):
    """窗口 × / 系统关闭必须发出 ``finished``。

    回归：两个对话框都重写了 ``closeEvent`` 且只 ``event.accept()``，
    ``QDialog`` 的默认实现（内部调 ``reject()`` 发 ``finished``）被跳过，
    主窗口因此一直缓存这个已隐藏的对话框；再点「关于」/ 再次发现新版本时
    只会 ``raise_()`` 一个不可见窗口，表现为「窗口只能打开一次」。
    """

    def test_about_close_by_window_button_emits_finished(self):
        dialog = AboutDialog(settings=self.settings, build_info=self.build)
        self.addCleanup(dialog.deleteLater)
        finished = []
        dialog.finished.connect(finished.append)
        dialog.show()
        QApplication.processEvents()
        dialog.close()                      # 等价于点标题栏的 ×
        QApplication.processEvents()
        self.assertFalse(dialog.isVisible())
        self.assertEqual(finished, [0])     # QDialog.Rejected

    def test_update_close_by_window_button_emits_finished(self):
        self.settings.auto_download = False
        dialog = UpdateDialog(_result(), settings=self.settings, build_info=self.build)
        self.addCleanup(dialog.deleteLater)
        finished, dismissed = [], []
        dialog.finished.connect(finished.append)
        dialog.later_requested.connect(lambda: dismissed.append(True))
        dialog.show()
        QApplication.processEvents()
        dialog.close()
        QApplication.processEvents()
        self.assertFalse(dialog.isVisible())
        self.assertEqual(finished, [0])
        self.assertEqual(dismissed, [True])  # 关窗按「下次再说」处理


class TestSidebarAboutEntry(_GuiTestBase):
    def test_about_button_emits_signal(self):
        sidebar = Sidebar()
        self.addCleanup(sidebar.deleteLater)
        captured = []
        sidebar.about_requested.connect(lambda: captured.append(True))
        sidebar.btn_about.click()
        self.assertEqual(captured, [True])
        self.assertEqual(sidebar.btn_about.text(), '关于')

    def test_about_button_follows_collapsed_rail(self):
        sidebar = Sidebar()
        self.addCleanup(sidebar.deleteLater)
        sidebar.set_collapsed(True)
        self.assertTrue(sidebar.collapsed)
        self.assertEqual(sidebar.btn_about.text(), '')
        sidebar.set_collapsed(False)
        self.assertFalse(sidebar.collapsed)
        self.assertEqual(sidebar.btn_about.text(), '关于')

    def test_settings_button_emits_signal_and_collapses(self):
        sidebar = Sidebar()
        self.addCleanup(sidebar.deleteLater)
        captured = []
        sidebar.settings_requested.connect(lambda: captured.append(True))
        sidebar.btn_settings.click()
        self.assertEqual(captured, [True])
        self.assertEqual(sidebar.btn_settings.text(), '设置')
        sidebar.set_collapsed(True)
        self.assertEqual(sidebar.btn_settings.text(), '')
        self.assertEqual(sidebar.btn_settings.toolTip(), '设置（Ctrl+,）')


if __name__ == '__main__':
    unittest.main()
