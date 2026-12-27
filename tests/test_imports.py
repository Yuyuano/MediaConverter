import unittest
import sys
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).parent))

from isolation import temp_data_root  # noqa: E402


class TestImports(unittest.TestCase):
    """Smoke test: verify all modules are importable without errors."""

    def test_import_core_constants(self):
        from core.constants import APP_VERSION, VIDEO_EXTS, IMAGE_EXTS, AUDIO_EXTS, ALL_MEDIA_EXTS
        self.assertIsInstance(APP_VERSION, str)
        for exts in (VIDEO_EXTS, IMAGE_EXTS, AUDIO_EXTS):
            self.assertIsInstance(exts, set)
            self.assertTrue(exts)
        self.assertEqual(ALL_MEDIA_EXTS, VIDEO_EXTS | IMAGE_EXTS | AUDIO_EXTS)
        self.assertTrue(len(ALL_MEDIA_EXTS) > 0)

    def test_import_core_options(self):
        from core.options import ConvertOptions
        opts = ConvertOptions()
        self.assertIsNone(opts.width)

    def test_import_core_validators(self):
        from core.validators import validate_extra_args, validate_output_dir, parse_size, SIZE_PRESETS
        self.assertTrue(callable(validate_extra_args))
        self.assertTrue(callable(validate_output_dir))
        self.assertTrue(callable(parse_size))
        self.assertEqual(parse_size('1920x1080'), (1920, 1080))
        self.assertIn('1080p', SIZE_PRESETS)

    def test_import_core_ffmpeg(self):
        from core.ffmpeg import FFmpegManager
        mgr = FFmpegManager()
        self.assertIsNotNone(mgr)

    def test_import_core_history(self):
        from core.history import HistoryManager
        mgr = HistoryManager()
        self.assertIsNotNone(mgr.history_dir)

    def test_import_core_converter(self):
        from core.converter import MediaConverter
        conv = MediaConverter()
        self.assertIsNotNone(conv)

    def test_import_core_queue(self):
        from core.queue import ConversionQueue, ConversionTask
        self.assertIsNotNone(ConversionQueue)
        self.assertIsNotNone(ConversionTask)

    def test_import_core_probe_and_builder(self):
        from core.probe import MediaProbe
        from core.command_builder import CommandBuilder
        from core.progress_parser import ProgressParser
        self.assertIsNotNone(MediaProbe)
        self.assertIsNotNone(CommandBuilder)
        self.assertIsNotNone(ProgressParser)

    def test_import_gui_main_window(self):
        from gui.main_window import MainWindow
        self.assertIsNotNone(MainWindow)

    def test_import_gui_pages(self):
        from gui.pages.convert_page import ConvertPage
        self.assertIsNotNone(ConvertPage)

    def test_import_gui_widgets(self):
        from gui.widgets.sidebar import Sidebar
        from gui.widgets.progress_panel import ProgressPanel
        from gui.widgets.param_panel import ParamPanel
        from gui.widgets.history_table import HistoryTable
        from gui.widgets.format_selector import FormatSelector
        from gui.widgets.file_drop import FileDropWidget
        self.assertIsNotNone(Sidebar)
        self.assertIsNotNone(ProgressPanel)
        self.assertIsNotNone(ParamPanel)
        self.assertIsNotNone(HistoryTable)
        self.assertIsNotNone(FormatSelector)
        self.assertIsNotNone(FileDropWidget)

    def test_import_gui_dialogs(self):
        from gui.dialogs.batch_dialog import BatchDialog
        from gui.dialogs.info_dialog import InfoDialog
        self.assertIsNotNone(BatchDialog)
        self.assertIsNotNone(InfoDialog)

    def test_import_gui_theme(self):
        from gui.theme import ThemeManager, format_log_html, get_theme
        self.assertIsNotNone(ThemeManager)
        self.assertIsNotNone(format_log_html)
        self.assertIsNone(get_theme())

    def test_import_core_ffmpeg_setup(self):
        from core import ffmpeg_setup
        self.assertTrue(hasattr(ffmpeg_setup, 'detect_ffmpeg'))
        self.assertTrue(hasattr(ffmpeg_setup, 'install_ffmpeg_via_winget'))
        self.assertTrue(hasattr(ffmpeg_setup, 'should_prompt_install'))

    def test_import_core_updater(self):
        from core import updater
        self.assertTrue(hasattr(updater, 'check_for_update'))
        self.assertTrue(hasattr(updater, 'detect_build_info'))
        self.assertTrue(hasattr(updater, 'UpdateSettings'))
        self.assertTrue(hasattr(updater, 'apply_update'))

    def test_import_gui_update_modules(self):
        from gui.dialogs.about_dialog import AboutDialog
        from gui.dialogs.update_dialog import UpdateDialog
        from gui.workers.update_worker import (
            UpdateCheckWorker, UpdateDownloadWorker,
        )
        self.assertIsNotNone(AboutDialog)
        self.assertIsNotNone(UpdateDialog)
        self.assertIsNotNone(UpdateCheckWorker)
        self.assertIsNotNone(UpdateDownloadWorker)

    def test_import_gui_install_ffmpeg_worker(self):
        from gui.workers.install_ffmpeg_worker import InstallFFmpegWorker
        self.assertIsNotNone(InstallFFmpegWorker)

    def test_import_tui_modules(self):
        from tui import i18n, log_bridge, worker
        from tui.app import MediaConverterTUI
        self.assertIsNotNone(MediaConverterTUI)
        self.assertTrue(hasattr(i18n, 't'))
        self.assertTrue(hasattr(worker, 'run_conversion'))
        self.assertTrue(hasattr(log_bridge, 'set_console_enabled'))

    def test_import_core_platform_compat(self):
        from core import platform_compat
        from core import paths
        self.assertIn(platform_compat.current_platform(),
                      (platform_compat.PLATFORM_WINDOWS, platform_compat.PLATFORM_MACOS,
                       platform_compat.PLATFORM_LINUX, platform_compat.PLATFORM_OTHER))
        self.assertTrue(platform_compat.FFMPEG_EXE.startswith('ffmpeg'))
        # 运行时目录按需创建：钉到临时目录里验证，别在仓库里真的造 history/ 与 tmp/
        with temp_data_root() as root:
            self.assertEqual(paths.history_dir(), root / 'history')
            self.assertTrue(paths.history_dir().is_dir())
            self.assertTrue(paths.tmp_dir().is_dir())

    def test_import_gui_workers(self):
        from gui.workers.convert_worker import ConvertWorker, BatchWorker
        from gui.workers.detect_worker import DetectWorker
        from gui.workers.crop_worker import CropWorker
        from gui.workers.info_worker import InfoWorker
        from gui.workers.thumbnail_worker import ThumbnailWorker
        from gui.workers.edit_workers import SpriteWorker, KeyframeWorker
        self.assertIsNotNone(ConvertWorker)
        self.assertIsNotNone(BatchWorker)
        self.assertIsNotNone(DetectWorker)
        self.assertIsNotNone(CropWorker)
        self.assertIsNotNone(InfoWorker)
        self.assertIsNotNone(ThumbnailWorker)
        self.assertIsNotNone(SpriteWorker)
        self.assertIsNotNone(KeyframeWorker)

    def test_import_core_edit_modules(self):
        """视频剪辑的 core 模块：零 Qt 依赖、import 期不加载 mpv。"""
        from core.analysis import build_analysis_command, summarize
        from core.edit import EditModel, format_timecode, parse_timecode
        from core.export_plan import atempo_chain, build_export_plan
        from core.preview_pipeline import PreviewPipeline, mpv_available
        from core.sprites import SpriteGenerator, plan_sprites
        self.assertIsNotNone(EditModel)
        self.assertIsNotNone(format_timecode)
        self.assertIsNotNone(parse_timecode)
        self.assertIsNotNone(PreviewPipeline)
        self.assertIsInstance(mpv_available(), bool)
        self.assertIsNotNone(SpriteGenerator)
        self.assertIsNotNone(plan_sprites)
        self.assertIsNotNone(build_analysis_command)
        self.assertIsNotNone(summarize)
        self.assertIsNotNone(build_export_plan)
        self.assertEqual(atempo_chain(4.0), ['atempo=2', 'atempo=2'])

    def test_import_gui_edit_page(self):
        from gui.pages.edit_page import EditPage
        from gui.widgets.edit_advanced import AdvancedPanel
        from gui.widgets.media_pool import MediaPool
        from gui.widgets.timeline import TimelineView
        from gui.workers.analysis_worker import AnalysisWorker, StreamsWorker
        from gui.workers.edit_export_worker import EditExportWorker
        self.assertIsNotNone(EditPage)
        self.assertIsNotNone(TimelineView)
        self.assertIsNotNone(MediaPool)
        self.assertIsNotNone(AdvancedPanel)
        self.assertIsNotNone(AnalysisWorker)
        self.assertIsNotNone(StreamsWorker)
        self.assertIsNotNone(EditExportWorker)

    def test_import_core_sequence_modules(self):
        """多段序列：纯逻辑 + 多输入 concat 导出命令构建"""
        from core.sequence import Sequence, SequenceClip
        from core.sequence_export import build_sequence_plan
        self.assertIsNotNone(Sequence)
        self.assertIsNotNone(SequenceClip)
        self.assertIsNotNone(build_sequence_plan)


if __name__ == '__main__':
    unittest.main()
