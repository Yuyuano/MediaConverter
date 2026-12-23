#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""GUI 跨平台适配测试（offscreen）

覆盖本轮跨平台改造的关键分支，且不依赖真实运行平台 —— 全部用
``patch.object(core.platform_compat, ...)`` 伪造 Windows / macOS / Linux：

* ``main.configure_application``：Linux 设置 .desktop 名、非 Windows 用 Fusion、
  图标 PNG 优先 ICO 回退；
* 打开目录统一走 ``platform_compat.open_path``（macOS 原实现必抛异常）；
* 非 Windows 的 FFmpeg 安装提示含 brew / apt 命令，Windows 仍弹 winget 询问；
* 非 Windows ``_apply_update`` 只提示手动更新，不调用更新器；
* 批量文件名清洗的平台差异（Windows 保留名 / 非法字符，POSIX 只禁 / 与 NUL）；
* 字体栈与控件高度策略按平台变化且 Windows 结果不变。
"""

import os
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PyQt6.QtWidgets import QApplication, QMessageBox, QPushButton  # noqa: E402

from core import platform_compat as pc  # noqa: E402
from core import updater  # noqa: E402
from gui import design as D  # noqa: E402
from gui import theme  # noqa: E402
from gui.dialogs.batch_dialog import _safe_name_part  # noqa: E402
from gui.main_window import MainWindow  # noqa: E402
from gui.pages.convert_page import ConvertPage  # noqa: E402
from gui.widgets.history_table import HistoryTable  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent

WIDGETSIZE_MAX = 16777215   # Qt 默认最大尺寸（未设置固定高度）


def platform(windows: bool = False, macos: bool = False):
    """构造三平台之一的补丁（IS_WINDOWS / IS_MACOS / IS_LINUX 全部改写）。"""
    return patch.multiple(
        pc, IS_WINDOWS=windows, IS_MACOS=macos,
        IS_LINUX=(not windows and not macos))


class _WindowStub:
    """免构造 MainWindow 的方法级桩对象（只提供被测方法用到的属性）。"""

    def __init__(self):
        self._update_dialog = None
        self._build_info = {}
        self.status = []
        self.quit_called = False

    def _set_status(self, msg):
        self.status.append(msg)

    def _confirm_quit_with_pending_work(self):
        """平台测试桩：默认没有正在运行的任务 / 未保存序列。"""
        return True

    def _quit_for_update(self):
        self.quit_called = True


class TestConfigureApplication(unittest.TestCase):
    """main.configure_application：样式 / 桌面入口 / 图标按平台配置"""

    def setUp(self):
        from main import configure_application
        self.configure = configure_application
        self.app = MagicMock()

    def test_linux_sets_desktop_file_and_fusion(self):
        with tempfile.TemporaryDirectory() as tmp, platform():
            self.configure(self.app, Path(tmp))
        self.app.setDesktopFileName.assert_called_once_with("mediaconverter")
        self.app.setStyle.assert_called_once_with("Fusion")

    def test_macos_uses_fusion_without_desktop_file(self):
        with tempfile.TemporaryDirectory() as tmp, platform(macos=True):
            self.configure(self.app, Path(tmp))
        self.app.setDesktopFileName.assert_not_called()
        self.app.setStyle.assert_called_once_with("Fusion")

    def test_windows_keeps_native_style(self):
        """Windows 零回归：不改样式、不设 .desktop 文件名。"""
        with tempfile.TemporaryDirectory() as tmp, platform(windows=True):
            self.configure(self.app, Path(tmp))
        self.app.setDesktopFileName.assert_not_called()
        self.app.setStyle.assert_not_called()

    def test_icon_prefers_png_then_ico(self):
        from gui.theme import find_app_icon

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            icon_dir = root / "ico"
            icon_dir.mkdir()
            self.assertIsNone(find_app_icon(root))
            (icon_dir / "Miku.ico").write_bytes(b"ico")
            self.assertEqual(find_app_icon(root).name, "Miku.ico")
            (icon_dir / "MediaConverter.png").write_bytes(b"png")
            self.assertEqual(find_app_icon(root).name, "MediaConverter.png")

    def test_icon_missing_does_not_touch_window_icon(self):
        with tempfile.TemporaryDirectory() as tmp, platform():
            self.configure(self.app, Path(tmp))
        self.app.setWindowIcon.assert_not_called()


class TestOpenPathIntegration(unittest.TestCase):
    """打开目录 / 定位文件统一走 platform_compat（macOS 上有 open -R 分支）"""

    def test_convert_page_open_output_dir_uses_open_path(self):
        stub = SimpleNamespace(_last_output=os.path.join("tmp", "out", "a.mp4"),
                               status_message=MagicMock())
        with patch.object(os.path, "isdir", return_value=True), \
                patch.object(pc, "open_path", return_value=True) as opened:
            ConvertPage._open_output_dir(stub)
        opened.assert_called_once()

    def test_convert_page_open_output_dir_failure_reports_status(self):
        stub = SimpleNamespace(_last_output=os.path.join("tmp", "out", "a.mp4"),
                               status_message=MagicMock())
        with patch.object(os.path, "isdir", return_value=True), \
                patch.object(pc, "open_path", return_value=False):
            ConvertPage._open_output_dir(stub)
        stub.status_message.emit.assert_called_once_with("无法打开输出目录")

    def test_history_table_open_dir_uses_open_path(self):
        stub = SimpleNamespace()
        with patch.object(os.path, "exists", return_value=True), \
                patch.object(pc, "open_path", return_value=True) as opened:
            HistoryTable._open_dir(stub, os.path.join("tmp", "out"))
        opened.assert_called_once_with(os.path.join("tmp", "out"))

    def test_history_table_open_dir_missing_shows_warning(self):
        stub = SimpleNamespace()
        with patch.object(os.path, "exists", return_value=False), \
                patch("gui.widgets.history_table.QMessageBox.warning") as warning:
            HistoryTable._open_dir(stub, os.path.join("tmp", "gone"))
        warning.assert_called_once()

    def test_no_star_dot_star_file_filters_left(self):
        """GTK / macOS 原生对话框里 *.* 看不到无扩展名文件，过滤串必须是 (*)。"""
        for rel in ("gui/widgets/file_drop.py", "gui/widgets/param_panel.py"):
            text = (ROOT / rel).read_text(encoding="utf-8")
            self.assertNotIn("(*.*)", text, rel)


class TestManualUpdateGuard(unittest.TestCase):
    """非 Windows 只能手动更新：提示 Release 页，绝不调用更新器"""

    def test_non_windows_apply_update_only_prompts(self):
        stub = _WindowStub()
        with patch.object(pc, "AUTO_UPDATE_SUPPORTED", False), \
                patch("gui.main_window.updater.apply_update") as apply_mock, \
                patch("gui.main_window.QMessageBox.information") as info_mock:
            MainWindow._apply_update(stub, "pkg.zip")
        apply_mock.assert_not_called()
        info_mock.assert_called_once()
        message = info_mock.call_args[0][2]
        self.assertIn("Release", message)
        self.assertIn("手动更新", info_mock.call_args[0][1])
        self.assertTrue(stub.status)

    def test_windows_still_applies_update(self):
        stub = _WindowStub()
        with patch.object(pc, "AUTO_UPDATE_SUPPORTED", True), \
                patch("gui.main_window.updater.apply_update") as apply_mock, \
                patch("gui.main_window.QTimer.singleShot") as single_shot:
            MainWindow._apply_update(stub, "pkg.zip")
        apply_mock.assert_called_once()
        single_shot.assert_called_once()


class TestStartupUpdateCheck(unittest.TestCase):
    """启动自动检查：每天第一次启动查一次，之后 6 小时内不重复"""

    @staticmethod
    def _stub(settings):
        stub = SimpleNamespace(_update_settings=settings, _update_check_worker=None)
        stub._on_update_checked = lambda result: None
        return stub

    def _settings(self, **overrides):
        settings = updater.UpdateSettings()
        for key, value in overrides.items():
            setattr(settings, key, value)
        return settings

    def test_skips_check_within_six_hours(self):
        """距上次尝试不足 6 小时：不再发请求。"""
        settings = self._settings(auto_check=True,
                                  last_attempt=time.time() - 600,
                                  last_check=time.time() - 600)
        stub = self._stub(settings)
        worker = MagicMock()
        worker.isRunning.return_value = False
        with platform(windows=True), \
                patch.object(pc, 'AUTO_UPDATE_SUPPORTED', True), \
                patch.dict(os.environ, {'MEDIACONVERTER_NO_UPDATE_CHECK': ''}), \
                patch('gui.main_window.UpdateCheckWorker', return_value=worker) as worker_cls:
            MainWindow._auto_check_updates(stub)
        worker_cls.assert_not_called()
        self.assertIsNone(stub._update_check_worker)

    def test_starts_check_after_six_hours(self):
        """超过 6 小时（例如第二天第一次启动）：正常发起检查。"""
        settings = self._settings(auto_check=True,
                                  last_attempt=time.time() - 7 * 3600,
                                  last_check=time.time() - 7 * 3600)
        stub = self._stub(settings)
        worker = MagicMock()
        worker.isRunning.return_value = False
        with platform(windows=True), \
                patch.object(pc, 'AUTO_UPDATE_SUPPORTED', True), \
                patch.dict(os.environ, {'MEDIACONVERTER_NO_UPDATE_CHECK': ''}), \
                patch('gui.main_window.UpdateCheckWorker', return_value=worker) as worker_cls:
            MainWindow._auto_check_updates(stub)
        worker_cls.assert_called_once()
        worker.start.assert_called_once()
        self.assertIs(stub._update_check_worker, worker)

    def test_auto_check_off_does_not_start(self):
        stub = self._stub(self._settings(auto_check=False, last_check=0.0))
        with platform(windows=True), \
                patch.object(pc, 'AUTO_UPDATE_SUPPORTED', True), \
                patch.dict(os.environ, {'MEDIACONVERTER_NO_UPDATE_CHECK': ''}), \
                patch('gui.main_window.UpdateCheckWorker') as worker_cls:
            MainWindow._auto_check_updates(stub)
        worker_cls.assert_not_called()

    def test_env_gate_disables_startup_check(self):
        stub = self._stub(self._settings(auto_check=True, last_check=0.0))
        with platform(windows=True), \
                patch.object(pc, 'AUTO_UPDATE_SUPPORTED', True), \
                patch.dict(os.environ, {'MEDIACONVERTER_NO_UPDATE_CHECK': '1'}), \
                patch('gui.main_window.UpdateCheckWorker') as worker_cls:
            MainWindow._auto_check_updates(stub)
        worker_cls.assert_not_called()


class TestInstallPrompt(unittest.TestCase):
    """FFmpeg 安装提示按平台分支（Windows winget / macOS brew / Linux apt）"""

    def _stub(self, ffmpeg_path=None):
        conv = SimpleNamespace(ffmpeg_path=ffmpeg_path)
        stub = SimpleNamespace(
            _converters={"video": conv},
            status=[],
            install_started=False,
        )
        stub._set_status = lambda msg: stub.status.append(msg)
        stub._start_install_ffmpeg = lambda: setattr(stub, "install_started", True)
        return stub

    def test_linux_hint_contains_apt(self):
        stub = self._stub()
        with patch.object(pc, "IS_WINDOWS", False), \
                patch.object(pc, "IS_MACOS", False), \
                patch.object(pc, "package_manager", return_value="apt"), \
                patch("gui.main_window.ffmpeg_setup.should_prompt_install",
                      return_value=True), \
                patch("gui.main_window.ffmpeg_setup.mark_prompted") as prompted, \
                patch("gui.main_window.QMessageBox.information") as info:
            MainWindow._maybe_prompt_install_ffmpeg(stub)
        text = info.call_args[0][2]
        self.assertIn("apt", text)
        self.assertFalse(stub.install_started)
        prompted.assert_any_call("skipped")

    def test_macos_hint_contains_brew(self):
        stub = self._stub()
        with patch.object(pc, "IS_WINDOWS", False), \
                patch.object(pc, "IS_MACOS", True), \
                patch.object(pc, "package_manager", return_value="brew"), \
                patch("gui.main_window.ffmpeg_setup.should_prompt_install",
                      return_value=True), \
                patch("gui.main_window.ffmpeg_setup.mark_prompted"), \
                patch("gui.main_window.QMessageBox.information") as info:
            MainWindow._maybe_prompt_install_ffmpeg(stub)
        self.assertIn("brew install ffmpeg", info.call_args[0][2])
        self.assertFalse(stub.install_started)

    def test_windows_still_offers_winget(self):
        stub = self._stub()
        with patch.object(pc, "IS_WINDOWS", True), \
                patch("gui.main_window.ffmpeg_setup.should_prompt_install",
                      return_value=True), \
                patch("gui.main_window.ffmpeg_setup.mark_prompted"), \
                patch("gui.main_window.QMessageBox.question",
                      return_value=QMessageBox.StandardButton.Yes) as question:
            MainWindow._maybe_prompt_install_ffmpeg(stub)
        question.assert_called_once()
        self.assertIn("winget", question.call_args[0][2])
        self.assertTrue(stub.install_started)

    def test_prompt_skipped_when_ffmpeg_available(self):
        stub = self._stub(ffmpeg_path="/usr/bin/ffmpeg")
        with patch("gui.main_window.QMessageBox.question") as question, \
                patch("gui.main_window.QMessageBox.information") as info:
            MainWindow._maybe_prompt_install_ffmpeg(stub)
        question.assert_not_called()
        info.assert_not_called()

    def test_install_log_has_no_hardcoded_prefix(self):
        """安装日志前缀不应写死 winget（Linux/macOS 走的是包管理器提示）。"""
        page = SimpleNamespace(progress_panel=MagicMock())
        stub = SimpleNamespace(stack=SimpleNamespace(currentIndex=lambda: 0),
                               pages={"video": page}, status=[])
        stub._set_status = lambda msg: stub.status.append(msg)
        MainWindow._on_install_log(stub, "some output")
        self.assertNotIn("winget:", stub.status[-1])
        page.progress_panel.append_log.assert_called_once()
        logged = page.progress_panel.append_log.call_args[0][1]
        self.assertNotIn("winget", logged.lower())


class TestFilenameSanitization(unittest.TestCase):
    """批量文件名清洗：Windows 严格，POSIX 只禁 / 与 NUL"""

    def test_windows_replaces_illegal_chars(self):
        with patch.object(pc, "IS_WINDOWS", True):
            cleaned = _safe_name_part('a<b>c:d"e/f\\g|h?i*j')
            self.assertEqual(cleaned, "a_b_c_d_e_f_g_h_i_j")
            self.assertNotIn("..", _safe_name_part("a..b"))

    def test_windows_reserved_names_get_prefix(self):
        with patch.object(pc, "IS_WINDOWS", True):
            for name in ("CON", "con", "PRN", "AUX", "NUL",
                         "COM1", "COM9", "LPT1", "LPT9", "CON.txt"):
                cleaned = _safe_name_part(name)
                self.assertNotEqual(cleaned.split(".")[0].upper(), name.split(".")[0].upper())
                self.assertTrue(cleaned.startswith("_"))

    def test_windows_strips_trailing_space_and_dot(self):
        with patch.object(pc, "IS_WINDOWS", True):
            self.assertEqual(_safe_name_part("name. "), "name")
            self.assertEqual(_safe_name_part("name..."), "name")

    def test_posix_keeps_legal_special_chars(self):
        with patch.object(pc, "IS_WINDOWS", False):
            self.assertEqual(_safe_name_part("a:b*c?.mp4"), "a:b*c?.mp4")
            self.assertEqual(_safe_name_part("a/b"), "a_b")
            self.assertEqual(_safe_name_part("a\x00b"), "a_b")
            self.assertEqual(_safe_name_part(""), "file")


class TestFontStack(unittest.TestCase):
    """字体栈按平台生成，Windows 前缀与改造前逐字一致"""

    def test_windows_stack_keeps_original_prefix(self):
        with platform(windows=True):
            stack = theme.gui_font_family_token()
        # 改造前 material.qss 的族名顺序（首个可用字体因此不变 = 渲染等价）
        self.assertTrue(stack.startswith(
            '"Segoe UI Variable Text", "Segoe UI Variable", "Segoe UI", '
            '"Microsoft YaHei UI", "Microsoft YaHei"'))
        self.assertTrue(stack.endswith("sans-serif"))
        self.assertIn("PingFang SC", stack)

    def test_macos_and_linux_use_platform_stacks(self):
        with platform(macos=True):
            mac_stack = theme.gui_font_family_token()
        with platform():
            linux_stack = theme.gui_font_family_token()
        self.assertIn("PingFang SC", mac_stack)
        self.assertIn("Hiragino Sans GB", mac_stack)
        self.assertNotIn("Segoe UI", mac_stack)
        self.assertIn("Noto Sans CJK SC", linux_stack)
        self.assertIn("WenQuanYi Micro Hei", linux_stack)
        self.assertNotEqual(mac_stack, linux_stack)

    def test_monospace_stack_per_platform(self):
        with platform(windows=True):
            win_mono = theme.monospace_font_family_token()
        with platform(macos=True):
            mac_mono = theme.monospace_font_family_token()
        with platform():
            linux_mono = theme.monospace_font_family_token()
        self.assertTrue(win_mono.startswith(
            '"Cascadia Mono", Consolas, "Courier New"'))
        self.assertIn("SF Mono", mac_mono)
        self.assertIn("DejaVu Sans Mono", linux_mono)
        for stack in (win_mono, mac_mono, linux_mono):
            self.assertTrue(stack.endswith("monospace"))

    def test_qss_template_renders_with_font_tokens(self):
        template = (ROOT / "gui" / "styles" / "material.qss").read_text(encoding="utf-8")
        tokens = dict(theme.LIGHT_TOKENS)
        tokens["icons_dir"] = "history/.icons/light"
        tokens["font_family"] = theme.gui_font_family_token()
        tokens["font_mono"] = theme.monospace_font_family_token()
        tokens.update(D.qss_min_heights())
        qss = template.format(**tokens)      # 缺 token 会 KeyError
        self.assertIn(f"font-family: {tokens['font_family']};", qss)
        self.assertIn(f"font-family: {tokens['font_mono']};", qss)
        self.assertIn(f"min-height: {tokens['minh_control']}px;", qss)
        self.assertIn(f"min-height: {tokens['minh_nav']}px;", qss)


class TestControlHeight(unittest.TestCase):
    """控件高度：Windows 固定 32/36，其它平台按字体行高增长"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_control_height_windows_unchanged(self):
        with platform(windows=True):
            self.assertEqual(D.control_height(D.H_BUTTON, 40), 32)
            self.assertEqual(D.control_height(D.H_NAV_ITEM, 40), 36)

    def test_control_height_grows_on_posix(self):
        with platform():
            self.assertGreaterEqual(D.control_height(D.H_BUTTON), D.H_BUTTON)
            self.assertGreater(D.control_height(D.H_BUTTON, 24), D.H_BUTTON)
            self.assertGreater(D.control_height(D.H_NAV_ITEM, 30), D.H_NAV_ITEM)
            self.assertEqual(D.control_height(D.H_BUTTON, 1), D.H_BUTTON)

    def test_apply_control_height_windows_fixed(self):
        btn = QPushButton("按钮")
        with platform(windows=True):
            D.apply_control_height(btn, D.H_BUTTON)
        self.assertEqual(btn.minimumHeight(), D.H_BUTTON)
        self.assertEqual(btn.maximumHeight(), D.H_BUTTON)

    def test_apply_control_height_posix_minimum_only(self):
        btn = QPushButton("按钮")
        with platform():
            D.apply_control_height(btn, D.H_BUTTON)
            expected = D.control_height(D.H_BUTTON)
        self.assertGreaterEqual(expected, D.H_BUTTON)
        self.assertEqual(btn.minimumHeight(), expected)
        self.assertEqual(btn.maximumHeight(), WIDGETSIZE_MAX)

    def test_shortcut_sequences_meta_alias_on_macos(self):
        with platform(windows=True):
            self.assertEqual(D.shortcut_sequences("Ctrl+O"), ["Ctrl+O"])
        with platform(macos=True):
            self.assertEqual(D.shortcut_sequences("Ctrl+O"),
                             ["Ctrl+O", "Meta+O"])
            self.assertEqual(D.shortcut_sequences("F1"), ["F1"])


class TestQssMinHeights(unittest.TestCase):
    """QSS min-height token：Windows 原值不变，其它平台随字体行高增长"""

    def test_windows_values_match_original_qss(self):
        with platform(windows=True):
            tokens = D.qss_min_heights()
        self.assertEqual(tokens, {"minh_control": "28",
                                  "minh_preset": "26",
                                  "minh_nav": "32"})

    def test_posix_values_grow_with_font_height(self):
        with platform():
            tokens = D.qss_min_heights(font_height=24)
        self.assertGreater(int(tokens["minh_control"]), 28)
        self.assertGreater(int(tokens["minh_preset"]), 26)
        self.assertGreaterEqual(int(tokens["minh_nav"]), 34)
        # 小字号时不低于 WinUI 原值
        with platform():
            small = D.qss_min_heights(font_height=10)
        self.assertEqual(int(small["minh_control"]), 28)
        self.assertEqual(int(small["minh_preset"]), 26)


class TestGpuVendors(unittest.TestCase):
    """GPU 厂商映射：Windows 三厂商不变，新增 apple / vaapi"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        from gui.widgets.param_panel import ParamPanel
        cls.ParamPanel = ParamPanel

    def _panel(self):
        panel = self.ParamPanel()
        panel.set_media_type("video")
        return panel

    def _gpu_labels(self, panel):
        labels = []
        for i in range(panel.combo_codec.count()):
            data = panel.combo_codec.itemData(i) or ""
            if any(key in data for key in ("nvenc", "amf", "qsv",
                                           "videotoolbox", "vaapi")):
                labels.append((data, panel.combo_codec.itemText(i)))
        return labels

    def test_app_vendor_labels(self):
        from gui.main_window import _GPU_VENDOR_LABELS as win_labels
        from gui.widgets.param_panel import _GPU_VENDOR_LABELS as panel_labels
        for labels in (win_labels, panel_labels):
            self.assertEqual(labels["nvidia"], "NVIDIA")
            self.assertEqual(labels["amd"], "AMD")
            self.assertEqual(labels["intel"], "Intel")
            self.assertEqual(labels["apple"], "Apple (VideoToolbox)")
            self.assertIn("VAAPI", labels["vaapi"])

    def test_apple_offers_videotoolbox_encoders(self):
        panel = self._panel()
        panel.set_gpu_available(True, "Apple (VideoToolbox)", "apple",
                                hardware_name="Apple M2")
        labels = self._gpu_labels(panel)
        self.assertIn(("h264_videotoolbox", "H.264 VideoToolbox (GPU)"), labels)
        self.assertIn(("hevc_videotoolbox", "H.265 VideoToolbox (GPU)"), labels)
        self.assertEqual(panel.combo_codec.currentData(), "h264_videotoolbox")
        self.assertTrue(panel.get_options().use_gpu)

    def test_apple_status_prefers_real_encoder(self):
        panel = self._panel()
        status = SimpleNamespace(
            usable=True, hardware_type="apple", hardware_name="Apple M2",
            reason="", required_version="", advice="",
            encoder="hevc_videotoolbox", message="")
        panel.set_gpu_status(status)
        self.assertEqual(panel.combo_codec.currentData(), "hevc_videotoolbox")

    def test_vaapi_offers_encoders_and_prefers_status_encoder(self):
        panel = self._panel()
        panel.set_gpu_available(True, "Intel/AMD (VAAPI)", "vaapi")
        labels = [data for data, _ in self._gpu_labels(panel)]
        self.assertIn("h264_vaapi", labels)
        self.assertIn("hevc_vaapi", labels)
        self.assertEqual(panel.combo_codec.currentData(), "h264_vaapi")

        status = SimpleNamespace(
            usable=True, hardware_type="vaapi", hardware_name="",
            reason="", required_version="", advice="",
            encoder="hevc_vaapi", message="")
        panel.set_gpu_status(status)
        self.assertEqual(panel.combo_codec.currentData(), "hevc_vaapi")

    def test_windows_vendors_unchanged_single_item(self):
        with platform(windows=True):
            for gpu_type, label in (("nvidia", "H.264 NVENC (GPU)"),
                                    ("amd", "H.264 AMF (GPU)"),
                                    ("intel", "H.264 QSV (GPU)")):
                panel = self._panel()
                panel.set_gpu_available(True, "", gpu_type)
                labels = self._gpu_labels(panel)
                self.assertEqual(len(labels), 1, gpu_type)
                self.assertEqual(labels[0][1], label)

    def test_unavailable_removes_all_gpu_codecs(self):
        panel = self._panel()
        for gpu_type in ("nvidia", "apple", "vaapi"):
            panel.set_gpu_available(True, "", gpu_type)
            self.assertTrue(self._gpu_labels(panel))
            panel.set_gpu_available(False, "", "")
            self.assertEqual(self._gpu_labels(panel), [])


if __name__ == "__main__":
    unittest.main()
