"""设置页（gui/pages/settings_page.py）测试（offscreen）。

只验证页面自身的读写/信号契约；把设置应用到转换页 / 剪辑页 / 主窗口由
``tests/test_gui_main_window.py`` 覆盖。运行时数据根目录用 isolation 夹具
隔离，不碰项目真实的 ``history/`` 与 ``tmp/``。
"""
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

ROOT = Path(__file__).parent.parent
import sys  # noqa: E402

sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).parent))

from PyQt6.QtCore import Qt  # noqa: E402
from PyQt6.QtGui import QImage  # noqa: E402
from PyQt6.QtWidgets import QApplication, QMessageBox  # noqa: E402

from core import proxy_cache  # noqa: E402
from core.app_settings import AppSettings  # noqa: E402
from gui.pages.settings_page import SettingsPage  # noqa: E402
from isolation import temp_data_root  # noqa: E402


class TestSettingsPage(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix='mediaconverter-settings-')
        self.addCleanup(self._tmp.cleanup)
        self.path = Path(self._tmp.name) / 'settings.json'
        self._root_ctx = temp_data_root()
        self.data_root = self._root_ctx.__enter__()
        self.addCleanup(self._root_ctx.__exit__, None, None, None)

        self.settings = AppSettings.load(self.path)
        self.theme = SimpleNamespace(current='light')
        self.history = MagicMock(name='HistoryManager')
        self.history.load_history.return_value = [{}, {}, {}]
        self.page = SettingsPage(self.settings, self.theme, self.history)
        self.addCleanup(self.page.deleteLater)
        self._seen = []
        for name in ('theme_selected', 'motion_changed', 'tray_setting_changed',
                     'hardware_acceleration_changed',
                     'preview_quality_changed', 'proxy_cache_mode_changed',
                     'default_output_dir_changed', 'history_limit_changed',
                     'history_cleared', 'background_changed', 'status_message'):
            getattr(self.page, name).connect(
                lambda *args, name=name: self._seen.append(
                    (name, args[0] if args else True)))

    # ── 工具 ──
    def _select(self, combo, value: str):
        index = combo.findData(value)
        self.assertGreaterEqual(index, 0, value)
        combo.setCurrentIndex(index)

    def _events(self, name: str) -> list:
        return [value for event, value in self._seen if event == name]

    # ── 构建 ──
    def test_construction_and_defaults(self):
        self.assertEqual(self.page.objectName(), 'settingsPage')
        self.assertEqual(self.page.combo_theme.currentData(), 'light')
        self.assertEqual(self.page.combo_motion.currentData(), 'system')
        self.assertEqual(self.page.combo_quality.currentData(), 'smart')
        self.assertEqual(self.page.combo_cache.currentData(), 'lru')
        self.assertTrue(self.page.chk_hardware.isChecked())
        self.assertEqual(self.page.spin_history_limit.value(), 20)
        self.assertTrue(self.page.input_output_dir.text() == '')
        self.assertIn('代理缓存', self.page.label_cache.text())
        self.assertEqual(self.page.spin_history_limit.minimum(), 5)
        self.assertEqual(self.page.spin_history_limit.maximum(), 200)
        self.assertFalse(self.page.chk_background.isChecked())
        self.assertFalse(self.page.chk_background.isEnabled())
        self.assertEqual(self.page.slider_background_opacity.value(), 35)
        self.assertEqual(self.page.combo_background_fit.currentData(), 'cover')

    def test_theme_selection_emits_and_persists(self):
        self._select(self.page.combo_theme, 'dark')
        self.assertEqual(self._events('theme_selected'), ['dark'])
        # 主题由 ThemeManager 持久化，AppSettings 不重复保存
        self.assertEqual(self.page.combo_theme.currentData(), 'dark')

    def test_motion_selection_emits_and_saves(self):
        self._select(self.page.combo_motion, 'off')
        self.assertEqual(self._events('motion_changed'), ['off'])
        self.assertEqual(AppSettings.load(self.path).motion_mode, 'off')

    def test_preview_quality_emits_and_saves(self):
        self._select(self.page.combo_quality, 'original')
        self.assertEqual(self._events('preview_quality_changed'), ['original'])
        self.assertEqual(AppSettings.load(self.path).preview_quality, 'original')
        self.assertTrue(self._events('status_message'))

    def test_hardware_acceleration_emits_and_saves(self):
        self.page.chk_hardware.setChecked(False)
        self.assertEqual(
            self._events('hardware_acceleration_changed'), [False])
        self.assertFalse(AppSettings.load(self.path).hardware_acceleration)
        self.assertIn('已关闭', self.page.label_hardware.text())
        self.page.chk_hardware.setChecked(True)
        self.assertEqual(
            self._events('hardware_acceleration_changed'), [False, True])
        self.assertTrue(AppSettings.load(self.path).hardware_acceleration)

    def test_hardware_status_shows_detected_gpu(self):
        status = SimpleNamespace(
            usable=True, hardware_name='NVIDIA RTX 4090',
            hardware_type='nvidia', message='', advice='', reason='')
        self.page.set_gpu_status(status)
        self.assertIn('RTX 4090', self.page.label_hardware.text())

    def test_cache_mode_emits_and_saves(self):
        self._select(self.page.combo_cache, 'off')
        self.assertEqual(self._events('proxy_cache_mode_changed'), ['off'])
        self.assertEqual(AppSettings.load(self.path).proxy_cache_mode, 'off')

    def test_cache_clear_button_empties_proxy_dir(self):
        cache_dir = proxy_cache.proxy_dir()
        cache_dir.mkdir(parents=True, exist_ok=True)
        dummy = cache_dir / 'dummy.mp4'
        dummy.write_bytes(b'x' * 128)
        self.assertGreater(proxy_cache.total_bytes(), 0)
        self.page.btn_clear_cache.click()
        self.assertFalse(dummy.exists())
        self.assertEqual(proxy_cache.total_bytes(), 0)
        self.assertTrue(any('清理预览缓存' in str(msg)
                            for msg in self._events('status_message')))

    def test_default_output_dir_applies_and_resets(self):
        self.page.input_output_dir.setText(r'D:\输出')
        self.page.input_output_dir.editingFinished.emit()
        self.assertEqual(self._events('default_output_dir_changed'), [r'D:\输出'])
        self.assertEqual(AppSettings.load(self.path).default_output_dir, r'D:\输出')
        self.page.btn_reset_dir.click()
        self.assertEqual(self._events('default_output_dir_changed')[-1], '')
        self.assertEqual(AppSettings.load(self.path).default_output_dir, '')

    def test_browse_output_dir(self):
        with patch('gui.pages.settings_page.QFileDialog.getExistingDirectory',
                   return_value=r'D:\videos'):
            self.page.btn_browse_dir.click()
        self.assertEqual(self.page.input_output_dir.text(), r'D:\videos')
        self.assertEqual(self._events('default_output_dir_changed'), [r'D:\videos'])

    def test_history_limit_emits_clamped_value(self):
        self.page.spin_history_limit.setValue(50)
        self.assertEqual(self._events('history_limit_changed'), [50])
        self.assertEqual(AppSettings.load(self.path).history_limit, 50)

    def test_clear_history_requires_confirmation(self):
        with patch('gui.pages.settings_page.QMessageBox.question',
                   return_value=QMessageBox.StandardButton.No):
            self.page.btn_clear_history.click()
        self.history.clear_history.assert_not_called()
        with patch('gui.pages.settings_page.QMessageBox.question',
                   return_value=QMessageBox.StandardButton.Yes):
            self.page.btn_clear_history.click()
        self.history.clear_history.assert_called_once()
        self.assertEqual(self._events('history_cleared'), [True])

    def test_refresh_syncs_from_settings(self):
        self.settings.set_preview_quality('standard')
        self.settings.set_proxy_cache_mode('off')
        self.settings.set_default_output_dir(r'D:\out')
        self.settings.set_history_limit(30)
        self.page.refresh()
        self.assertEqual(self.page.combo_quality.currentData(), 'standard')
        self.assertEqual(self.page.combo_cache.currentData(), 'off')
        self.assertEqual(self.page.input_output_dir.text(), r'D:\out')
        self.assertEqual(self.page.spin_history_limit.value(), 30)
        self.assertEqual(self._seen, [], 'refresh 不能触发保存信号')

    def test_libmpv_status_label_after_show(self):
        self.page.show()
        QApplication.processEvents()
        self.assertIn('预览运行库', self.page.label_libmpv.text())

    # ── 自定义背景 ──
    def _background_image(self) -> str:
        path = self.path.parent / 'wall.png'
        image = QImage(80, 45, QImage.Format.Format_RGB32)
        image.fill(Qt.GlobalColor.red)
        self.assertTrue(image.save(str(path)))
        return str(path)

    def test_pick_background_enables_and_saves(self):
        path = self._background_image()
        with patch('gui.pages.settings_page.QFileDialog.getOpenFileName',
                   return_value=(path, '')):
            self.page.btn_background_pick.click()
        loaded = AppSettings.load(self.path)
        self.assertTrue(loaded.background_enabled)
        self.assertEqual(loaded.background_image, path)
        self.assertTrue(self.page.chk_background.isChecked())
        self.assertTrue(self.page.chk_background.isEnabled())
        self.assertIn('wall.png', self.page.label_background.text())
        self.assertTrue(self._events('background_changed'))

    def test_invalid_background_is_rejected(self):
        bad = self.path.parent / 'bad.jpg'
        bad.write_text('not an image', encoding='utf-8')
        with patch('gui.pages.settings_page.QFileDialog.getOpenFileName',
                   return_value=(str(bad), '')), \
                patch('gui.pages.settings_page.QMessageBox.warning') as warn:
            self.page.btn_background_pick.click()
        warn.assert_called_once()
        self.assertEqual(AppSettings.load(self.path).background_image, '')

    def test_background_sliders_save_and_emit(self):
        path = self._background_image()
        self.page._settings.set_background(enabled=True, image=path)
        self.page.refresh()
        before = len(self._events('background_changed'))
        self.page.slider_background_opacity.setValue(61)
        self.page.slider_background_blur.setValue(7)
        self.page.slider_background_dim.setValue(33)
        self._select(self.page.combo_background_fit, 'contain')
        # 滑条写盘 / 重绘信号做了防抖：停顿（或松手）后统一刷一次
        self.page._flush_background_change()
        self._events_after_flush = len(self._events('background_changed'))
        loaded = AppSettings.load(self.path)
        self.assertEqual(loaded.background_opacity, 61)
        self.assertEqual(loaded.background_blur, 7)
        self.assertEqual(loaded.background_dim, 33)
        self.assertEqual(loaded.background_fit, 'contain')
        # 合并后至少一次（combo 立即 + 滑条防抖合并各一次），不再每个 tick 都写盘
        self.assertGreaterEqual(self._events_after_flush, before + 1)
        self.assertEqual(self.page.label_background_opacity.text(), '61%')
        self.assertEqual(self.page.label_background_blur.text(), '7 px')
        self.assertEqual(self.page.label_background_dim.text(), '33%')

    def test_background_toggle_and_clear(self):
        path = self._background_image()
        self.page._settings.set_background(enabled=True, image=path)
        self.page.refresh()
        self.page.chk_background.setChecked(False)
        self.assertFalse(AppSettings.load(self.path).background_enabled)
        self.assertTrue(self.page.slider_background_opacity.isEnabled())
        self.page.btn_background_clear.click()
        loaded = AppSettings.load(self.path)
        self.assertEqual(loaded.background_image, '')
        self.assertFalse(loaded.background_enabled)
        self.assertFalse(self.page.chk_background.isEnabled())
        self.assertEqual(self.page.label_background.text(), '未选择图片')

    def test_refresh_syncs_background_without_emitting(self):
        path = self._background_image()
        self.settings.set_background(enabled=True, image=path,
                                     opacity=48, blur=4, dim=32,
                                     fit='stretch')
        self.page.refresh()
        self.assertTrue(self.page.chk_background.isChecked())
        self.assertEqual(self.page.slider_background_opacity.value(), 48)
        self.assertEqual(self.page.slider_background_blur.value(), 4)
        self.assertEqual(self.page.slider_background_dim.value(), 32)
        self.assertEqual(self.page.combo_background_fit.currentData(),
                         'stretch')
        self.assertFalse(self._events('background_changed'))


if __name__ == '__main__':
    unittest.main()
