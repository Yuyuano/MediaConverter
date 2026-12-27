#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""MediaConverter TUI 主程序（Textual 全屏界面）—— 只做 UI

布局：``Header`` + 左栏配置（媒体类型 / 文件 / 输出格式 / 参数 / 输出目录）
+ 右栏（状态 + 进度 + 日志·结果 ``TabbedContent``）+ ``Footer``。

线程模型：所有耗时动作（初始化、探测、转换、批量、黑边检测、取消清理）
都经 ``@work(thread=True)`` 在后台线程执行，业务实现在 :mod:`tui.worker`；
工作线程的进度回调统一走 :meth:`MediaConverterTUI._post` →
``call_from_thread`` 投递到 UI 线程，绝不直接改控件。

快捷键：c 转换、x 取消、b 批量、p 预览命令、i 读取信息、d 检测黑边、
f 过滤、r 刷新历史、q 退出。

跨平台：平台差异（FFmpeg 安装命令、自动更新、命令回显引用、可执行文件名）
一律经 :mod:`core.platform_compat`；缺字终端可设 ``MEDIACONVERTER_ASCII=1``
把日志前缀 ``✖/⚠`` 换成 ASCII 的 ``x/!``。
"""

import asyncio
import logging
import threading
import time
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

from textual import work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.css.query import NoMatches
from textual.widgets import (
    Button,
    DataTable,
    Footer,
    Header,
    Input,
    Label,
    ProgressBar,
    RichLog,
    Select,
    Static,
    Switch,
    TabPane,
    TabbedContent,
)
# Textual 的 Select 对未知值抛 InvalidSelectValueError（不是 ValueError 子类），
# 历史 / 预设回放必须显式捕获，避免未捕获异常把界面打崩。
from textual.widgets._select import InvalidSelectValueError

from core import paths as app_paths
from core import platform_compat as pc
from core import presets as preset_store
from core import updater
from core.constants import APP_VERSION
from core.converter import MediaConverter
from core.options import MAX_LOOKAHEAD
from core.validators import validate_output_dir, validate_output_path

from .i18n import t
from .log_bridge import (
    attach_tui_log_handler,
    detach_tui_log_handler,
    ensure_tui_log_handler,
    mute_console_logging,
    restore_console_logging,
)
from .worker import (
    AUDIO_CODEC_CHOICES,
    CODEC_CHOICES,
    FORMATS,
    MEDIA_TYPES,
    PRESET_CHOICES,
    RATE_CONTROL_CHOICES,
    RESOLUTION_CHOICES,
    ROTATE_CHOICES,
    ConvertRequest,
    Events,
    auto_install_supported,
    batch_requests_from_text,
    bootstrap,
    build_options,
    command_preview,
    detect_crop,
    ffmpeg_source_label,
    gpu_advice_pairs,
    gpu_display_label,
    gpu_status_message,
    history_rows,
    install_ffmpeg,
    is_core_gpu_log,
    is_core_gpu_noise,
    localize_core_gpu_log,
    localize_core_log,
    manual_install_hint,
    mark_install_prompted,
    media_type_of,
    output_path,
    phase_label,
    probe_file,
    run_batch,
    run_conversion,
    should_prompt_install,
    summary_lines,
    unique_path,
)


# 弹窗与界面辅助函数已拆分到 tui/modals_*.py 与 tui/ui_helpers.py；
# 这里 re-export，保持既有 from tui.app import ... 的引用路径不变。
from .modals_files import (  # noqa: F401
    BatchModal,
    CommandModal,
    ConfirmModal,
    OverwriteModal,
    TextPromptModal,
)
from .modals_install import InstallFFmpegModal  # noqa: F401
from .modals_update import AboutModal, UpdateModal  # noqa: F401
from .ui_helpers import (  # noqa: F401
    ASCII_SYMBOLS_ENV,
    _TRUE_VALUES,
    _audio_bitrate_options,
    _auto_update_supported,
    _build_kind_text,
    _level_prefix,
    _select_options,
    _symbol,
    _use_ascii_symbols,
)

logger = logging.getLogger('MediaConverter')

# 结果表列数（时间 / 文件 / 格式 / 输出或状态）
_RESULT_COLUMNS = 4

# 结果表最多保留的行数：防止长会话 / 批量任务把 _rows 与 DataTable 撑成无界内存
_RESULT_ROW_LIMIT = 500

# 过滤输入去抖（秒）：每键重绘整张表在大结果集上会卡输入
_FILTER_DEBOUNCE_SECONDS = 0.15

# 忙碌 / 安装中按 q 的「再按一次强制退出」时间窗（秒）
_FORCE_QUIT_WINDOW = 3.0

# 模态窗打开时需要拦截的全局动作（q / r / ctrl+r / t / z / f）：
# 这些动作不经过 _reject_when_modal，不拦会在弹窗上叠动作或改掉背后表单。
_MODAL_BLOCKED_ACTIONS = frozenset({
    'quit', 'refresh_history', 'replay_history', 'toggle_theme',
    'toggle_pause', 'focus_filter',
})


# TUI 主题：只提供与 GUI 对应的明暗两套（Textual 内置主题）
THEME_DARK = 'textual-dark'
THEME_LIGHT = 'textual-light'
_THEME_NAMES = (THEME_LIGHT, THEME_DARK)


def _theme_pref_path() -> Path:
    """TUI 主题偏好文件（与历史记录同一运行时数据目录）。"""
    return app_paths.history_dir() / '.tui_theme_pref'


def _load_theme_pref() -> str:
    """读取主题偏好；缺失 / 非法时返回深色（终端默认观感）。"""
    try:
        text = _theme_pref_path().read_text(encoding='utf-8').strip()
    except (OSError, UnicodeDecodeError):
        return THEME_DARK
    return text if text in _THEME_NAMES else THEME_DARK


def _save_theme_pref(name: str) -> None:
    """持久化主题偏好（失败只记 debug 日志）。"""
    if name not in _THEME_NAMES:
        return
    try:
        path = _theme_pref_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(name, encoding='utf-8')
    except OSError as exc:
        logger.debug('TUI 主题偏好保存失败: %s', exc)


# ==================== 主应用 ====================


class MediaConverterTUI(App):
    """MediaConverter 的 Textual 主界面"""

    TITLE = f'MediaConverter v{APP_VERSION}'
    CSS = """
    #body { height: 1fr; }
    #sidebar { width: 50; border-right: heavy $panel; padding: 0 1; }
    /* 窄终端（< 90 列）：侧栏收窄到 34 列，把宽度让给右侧进度 / 日志 / 结果。
       由 on_resize 按终端宽度切换 .narrow 类（Textual 无 media query）。 */
    #sidebar.narrow { width: 34; }
    /* Textual 容器默认 height: 1fr；左栏内必须全部改成 auto，否则
       参数组会撑满视口、子控件溢出压盖下方控件且侧栏无法滚动 */
    #sidebar > Vertical, #sidebar > Horizontal { height: auto; }
    #video-params, #image-params, #audio-params { height: auto; }
    #sidebar .section { margin-top: 1; text-style: bold; color: $accent; }
    #sidebar .info { color: $text-muted; }
    #sidebar Input { margin-bottom: 0; }
    #sidebar Select { margin-bottom: 0; }
    #size-row { height: auto; }
    #size-row Input { width: 1fr; }
    #img-size-row { height: auto; }
    #img-size-row Input { width: 1fr; }
    .switch-row { height: auto; align-vertical: middle; }
    .switch-row Label { margin-left: 1; padding-top: 1; }
    #crop-row { height: auto; }
    #crop-row Input { width: 1fr; }
    #sidebar .param-label { margin-top: 0; margin-bottom: 0; }
    #btn-row { height: auto; margin-top: 1; }
    .button-row { height: auto; align-horizontal: center; }
    .button-row Button { margin: 0 1; }
    #main { width: 1fr; padding: 0 1; }
    #phase { text-style: bold; color: $accent; }
    # Textual 默认 Bar { width: 32 }，窄终端（80 列时 #main 仅 30 列）会溢出
    # 终端右边界；显式改成 1fr 让它跟随容器宽度。
    #progress { margin: 1 0 0 0; width: 1fr; }
    #eta { color: $text-muted; }
    #ffmpeg-line { color: $text-muted; height: 1; }
    #tabs { height: 1fr; }
    #log { height: 1fr; }
    #result-tools { height: auto; }
    #result-tools Input { width: 1fr; }
    #result-tools Button { margin-left: 1; }
    #filter { margin-bottom: 1; }
    #results { height: 1fr; }
    """
    BINDINGS = [
        # Footer 只展示高频按键（c/x/b/p/q/f1）；其余用 show=False 保留可用但不占
        # Footer 空间——13 个条目在 120 列终端里也会溢出（末尾被断成 "palet te"）。
        Binding('c', 'convert', t('开始转换', 'Convert')),
        Binding('x', 'cancel', t('取消任务', 'Cancel task')),
        Binding('b', 'batch', t('批量转换', 'Batch')),
        Binding('p', 'preview', t('预览命令', 'Preview command')),
        Binding('i', 'probe', t('读取文件信息', 'Read file info'), show=False),
        Binding('d', 'detect_crop', t('检测黑边', 'Detect crop'), show=False),
        Binding('f', 'focus_filter', t('过滤结果', 'Filter results'), show=False),
        Binding('r', 'refresh_history', t('刷新历史', 'Refresh history'), show=False),
        Binding('ctrl+r', 'replay_history', t('回放选中历史', 'Replay selected history'),
                show=False),
        Binding('t', 'toggle_theme', t('切换主题', 'Toggle theme'), show=False),
        Binding('z', 'toggle_pause', t('暂停/恢复队列', 'Pause/resume queue'), show=False),
        Binding('f1', 'about', t('关于', 'About')),
        Binding('q', 'quit', t('退出', 'Quit')),
    ]

    def __init__(self, converter: Optional[MediaConverter] = None,
                 update_settings: Optional[updater.UpdateSettings] = None,
                 *, smoke: bool = False):
        """
        初始化应用

        Args:
            converter: 可注入的转换器（测试用）；None 时新建一个
            update_settings: 可注入的更新设置（测试用）；None 时读取
                ``history/update.json``（与 GUI 共用同一份偏好）
            smoke: 打包自检模式：不创建转换器、不读偏好、不访问磁盘运行时数据
        """
        super().__init__()
        # 先静音控制台日志，再创建 converter：Textual 启动空窗期产生的日志
        # 同样不能写终端（入口 tui.py 已经关过一次闸门，此处兜底）
        self._muted_console = mute_console_logging()
        self._smoke = bool(smoke)

        if converter is not None:
            self.converter = converter
        elif self._smoke:
            # 自检不创建 MediaConverter（其 HistoryManager 会创建 history/）
            self.converter = None
        else:
            self.converter = MediaConverter()
        self.sub_title = t('媒体格式转换工具', 'Media conversion tool')

        self._media_type = 'video'
        self._file_info: Dict = {}
        self._log_handler = None
        self._busy = False
        self._cancel_requested = False
        self._mode: Optional[str] = None            # 'single' / 'batch'
        self._pending_request: Optional[ConvertRequest] = None
        self._batch_total = 0
        self._batch_done = 0
        self._rows: List[Tuple[str, str, str, str]] = []
        # UI 线程判定用 Textual 的 App._thread_id（在 run_async 里按实际运行线程
        # 设置/清零）；构造时采样 threading.get_ident() 在「A 线程构造、B 线程 run」
        # 的宿主里会把后台线程误判成 UI 线程。
        # 界面挂载前收到的后台事件先缓存，挂载完成后再回放（初始化日志不丢）
        self._mounted = False
        # 退出 / 强制退出后丢弃所有后台事件（列表不再增长，也不回放）。
        # 注意不要命名为 _closing：Textual MessagePump 自己用 _closing 控制消息循环。
        self._shutting_down = False
        self._pending_events: List[Tuple[str, tuple]] = []
        # 进度事件节流时间戳按 kind 分开计时：core 每条进度行会依次触发
        # progress → pct → eta，共用一个时间戳会把后两者整场丢掉。
        # 节流状态被 UI 线程与批量 worker 并发读写，必须加锁；被节流掉的事件
        # 暂存在 _pending_progress，任务结束时补发最后一条（尾部不丢）。
        self._progress_lock = threading.Lock()
        self._last_progress_post: Dict[str, float] = {}
        self._pending_progress: Dict[str, Tuple[str, tuple]] = {}
        # 取消去重：一次任务只派发一个取消 worker，重复按 x 不叠加 cleanup
        self._cancelling = False
        # 强制退出时间戳（忙碌 / winget 安装中首次按 q 记录，窗内再按一次强制退出）
        self._force_quit_at = 0.0
        # winget 安装任务的取消事件（P1 #10：强制退出 / 按 x 可终止 winget 进程树）
        self._install_cancel_event = threading.Event()
        self._install_prompt_pending = False
        # FFmpeg/GPU 初始化是否完成（未完成时探测会缺 ffprobe，需要提示而不是静默失败）
        self._runtime_ready = False
        # 是否正在通过 winget 安装 FFmpeg（安装期间禁止起转换任务）
        self._installing_ffmpeg = False
        # 更新设置（history/update.json，与 GUI 共用）与构建形态（决定更新包类型）
        self._update_settings = (
            update_settings if update_settings is not None
            else (updater.UpdateSettings() if self._smoke
                  else updater.UpdateSettings.load())
        )
        self._build_info = updater.detect_build_info('tui')
        # 同一版本在一次会话内只自动提醒一次（「下次再说」也记在这里）
        self._notified_versions: set[str] = set()
        # 自动检查每会话最多触发一次（避免安装 FFmpeg 后重新初始化时重复请求）
        self._auto_check_started = False
        # 主题（明 / 暗）与历史记录回放
        self._theme_name = THEME_DARK if self._smoke else _load_theme_pref()
        self._history_records: List[Dict] = []
        self._row_records: List[Optional[Dict]] = []
        self._visible_records: List[Optional[Dict]] = []
        # 批量队列（暂停 / 恢复）与预设
        self._batch_queue = None
        self._batch_paused = False
        self._all_presets: List[Dict] = []
        self._presets_loaded = False
        self._preset_choices: List[Dict] = []
        # 结果过滤去抖计时器（每次按键重置）
        self._filter_timer = None

    # ---------------- 布局 ----------------

    def compose(self) -> ComposeResult:
        """组装界面：Header + 左栏配置 + 右栏进度/日志/结果 + Footer"""
        yield Header(show_clock=True)
        with Horizontal(id='body'):
            with VerticalScroll(id='sidebar'):
                yield Static(t('媒体类型', 'Media type'), classes='section')
                yield Select(
                    [(t(zh, en), value) for value, zh, en in (
                        ('video', '视频', 'Video'),
                        ('image', '图片', 'Image'),
                        ('audio', '音频', 'Audio'),
                    )],
                    value='video',
                    allow_blank=False,
                    id='media-type',
                )

                yield Static(t('输入文件', 'Input file'), classes='section')
                yield Input(
                    placeholder=t('输入或粘贴媒体文件路径，回车读取信息',
                                  'Type or paste a media path, Enter to read info'),
                    id='input-file',
                )
                # 文件信息来自媒体元数据 / 用户路径：禁止 markup，避免 [ ] 被解析
                yield Static('', id='file-info', classes='info', markup=False)

                yield Static(t('输出格式', 'Output format'), classes='section')
                yield Select(
                    [(fmt.upper(), fmt) for fmt in FORMATS['video']],
                    value='mp4',
                    allow_blank=False,
                    id='format',
                )

                with Vertical(id='video-params'):
                    yield Static(t('视频参数', 'Video options'), classes='section')
                    yield Label(t('分辨率', 'Resolution'), classes='info')
                    yield Select(
                        _select_options(RESOLUTION_CHOICES),
                        value='',
                        allow_blank=False,
                        id='resolution',
                    )
                    with Horizontal(id='size-row'):
                        yield Input(placeholder=t('宽（自定义）', 'Width (custom)'), id='width')
                        yield Input(placeholder=t('高（自定义）', 'Height (custom)'), id='height')
                    yield Input(placeholder=t('帧率，如 30；留空=原帧率', 'FPS e.g. 30; empty = source'),
                                id='fps')
                    yield Input(placeholder=t('质量 CRF 0-51；留空=默认', 'Quality CRF 0-51; empty = default'),
                                id='quality')
                    yield Input(placeholder=t('码率，如 2M；留空=自动', 'Bitrate e.g. 2M; empty = auto'),
                                id='bitrate')
                    yield Label(t('视频编码器', 'Video codec'), classes='info param-label',
                                id='lbl-codec')
                    yield Select(_select_options(CODEC_CHOICES), value='', allow_blank=False,
                                 id='codec')
                    yield Label(t('编码预设', 'Preset'), classes='info param-label',
                                id='lbl-preset')
                    yield Select(_select_options(PRESET_CHOICES), value='', allow_blank=False,
                                 id='preset')
                    yield Label(t('码率控制', 'Rate control'), classes='info param-label',
                                id='lbl-rate-control')
                    yield Select(_select_options(RATE_CONTROL_CHOICES),
                                 value='', allow_blank=False, id='rate-control')
                    yield Input(
                        placeholder=t(f'lookahead 帧数 0-{MAX_LOOKAHEAD}；留空=自动',
                                      f'Lookahead frames 0-{MAX_LOOKAHEAD}; empty = auto'),
                        id='lookahead')
                    with Horizontal(classes='switch-row'):
                        yield Switch(value=False, id='use-gpu')
                        yield Label(t('GPU 加速', 'GPU acceleration'))
                    yield Input(placeholder=t('开始时间，如 00:00:10', 'Start time e.g. 00:00:10'),
                                id='start-time')
                    yield Input(placeholder=t('裁剪时长，如 30 或 00:00:30', 'Duration e.g. 30'),
                                id='trim-duration')
                    yield Label(t('音频格式', 'Audio format'), classes='info param-label',
                                id='lbl-v-audio-codec')
                    yield Select(_select_options(AUDIO_CODEC_CHOICES), value='', allow_blank=False,
                                 id='v-audio-codec')
                    yield Label(t('音频码率', 'Audio bitrate'), classes='info param-label',
                                id='lbl-v-audio-bitrate')
                    yield Select(_audio_bitrate_options(), value='', allow_blank=False,
                                 id='v-audio-bitrate')
                    with Horizontal(classes='switch-row'):
                        yield Switch(value=False, id='stream-copy')
                        yield Label(t('流复制（不重编码）', 'Stream copy (no re-encode)'))
                    with Horizontal(classes='switch-row'):
                        yield Switch(value=False, id='remove-audio')
                        yield Label(t('移除音频', 'Remove audio'))
                    yield Label(t('旋转', 'Rotate'), classes='info param-label',
                                id='lbl-rotate')
                    yield Select(_select_options(ROTATE_CHOICES), value='', allow_blank=False,
                                 id='rotate')
                    with Horizontal(classes='switch-row'):
                        yield Switch(value=False, id='flip-h')
                        yield Label(t('水平翻转', 'Flip horizontally'))
                    with Horizontal(classes='switch-row'):
                        yield Switch(value=False, id='flip-v')
                        yield Label(t('垂直翻转', 'Flip vertically'))
                    yield Label(t('裁剪（宽 / 高 / x / y）', 'Crop (w / h / x / y)'), classes='info')
                    with Horizontal(id='crop-row'):
                        yield Input(placeholder='w', id='crop-w')
                        yield Input(placeholder='h', id='crop-h')
                        yield Input(placeholder='x', id='crop-x')
                        yield Input(placeholder='y', id='crop-y')
                    yield Button(t('检测黑边 (d)', 'Detect crop (d)'), id='btn-crop')

                with Vertical(id='image-params'):
                    yield Static(t('图片参数', 'Image options'), classes='section')
                    yield Input(placeholder=t('质量 1-100；留空=默认 85', 'Quality 1-100; empty = 85'),
                                id='img-quality')
                    with Horizontal(id='img-size-row'):
                        yield Input(placeholder=t('宽（可选）', 'Width (optional)'), id='img-width')
                        yield Input(placeholder=t('高（可选）', 'Height (optional)'), id='img-height')

                with Vertical(id='audio-params'):
                    yield Static(t('音频参数', 'Audio options'), classes='section')
                    yield Label(t('音频格式', 'Audio format'), classes='info param-label',
                                id='lbl-a-audio-codec')
                    yield Select(_select_options(AUDIO_CODEC_CHOICES), value='', allow_blank=False,
                                 id='a-audio-codec')
                    yield Label(t('音频码率', 'Audio bitrate'), classes='info param-label',
                                id='lbl-a-audio-bitrate')
                    yield Select(_audio_bitrate_options(), value='', allow_blank=False,
                                 id='a-audio-bitrate')

                yield Static(t('输出目录', 'Output directory'), classes='section')
                yield Input(
                    placeholder=t('留空 = 与源文件同目录', 'Empty = same folder as source'),
                    id='output-dir',
                )

                yield Static(t('参数预设', 'Presets'), classes='section')
                yield Select(
                    [(t('（暂无预设）', '(no presets)'), '')],
                    value='', allow_blank=False, id='preset-scheme',
                )
                with Horizontal(classes='button-row'):
                    yield Button(t('应用预设', 'Apply preset'), id='btn-preset-apply')
                    yield Button(t('保存预设…', 'Save preset…'), id='btn-preset-save')
                with Horizontal(classes='button-row'):
                    yield Button(t('导入预设…', 'Import presets…'), id='btn-preset-import')
                    yield Button(t('导出预设…', 'Export presets…'), id='btn-preset-export')

                with Vertical(id='btn-row'):
                    with Horizontal(classes='button-row'):
                        yield Button(t('开始转换 (c)', 'Convert (c)'), variant='primary',
                                     id='btn-convert')
                        yield Button(t('取消 (x)', 'Cancel (x)'), id='btn-cancel', disabled=True)
                    with Horizontal(classes='button-row'):
                        yield Button(t('批量 (b)', 'Batch (b)'), id='btn-batch')
                        yield Button(t('预览 (p)', 'Preview (p)'), id='btn-preview')
                    with Horizontal(classes='button-row'):
                        yield Button(t('暂停队列 (z)', 'Pause queue (z)'),
                                     id='btn-pause', disabled=True)
                    with Horizontal(classes='button-row'):
                        yield Button(t('切换主题 (t)', 'Toggle theme (t)'), id='btn-theme')

            with Vertical(id='main'):
                yield Static(t('就绪 — 选择文件后按 c 开始转换', 'Ready — pick a file, then press c'),
                             id='phase', markup=False)
                yield ProgressBar(total=100, show_eta=False, id='progress')
                # ETA / FFmpeg 原始进度行（含 [hevc @ 0x…] 等方括号）：禁止 markup
                yield Static('', id='eta', markup=False)
                yield Static('', id='ffmpeg-line', markup=False)
                with TabbedContent(id='tabs'):
                    with TabPane(t('📋 日志', '📋 Log'), id='pane-log'):
                        yield RichLog(wrap=True, markup=False, max_lines=2000, id='log')
                    with TabPane(t('📊 结果', '📊 Results'), id='pane-result'):
                        with Horizontal(id='result-tools'):
                            yield Input(
                                placeholder=t('过滤结果（f 聚焦）…', 'Filter results (press f)…'),
                                id='filter',
                            )
                            yield Button(t('回放选中 (Ctrl+R)', 'Replay selected (Ctrl+R)'),
                                         id='btn-replay')
                        yield DataTable(cursor_type='row', id='results')
        yield Footer()

    def _apply_narrow_layout(self, width: int) -> None:
        """按终端宽度切换窄屏布局：< 90 列时侧栏收窄，把宽度让给主区。"""
        try:
            sidebar = self.query_one('#sidebar')
        except Exception:  # noqa: BLE001 - 挂载前 / 测试替身时无此控件
            return
        if width < 90:
            sidebar.add_class('narrow')
        else:
            sidebar.remove_class('narrow')

    def on_resize(self, event) -> None:
        self._apply_narrow_layout(event.size.width)

    def on_mount(self) -> None:
        """挂载后：建结果表、接日志桥接、启动后台初始化"""
        self._apply_narrow_layout(self.size.width)
        table = self.query_one('#results', DataTable)
        table.add_columns(
            t('时间', 'Time'),
            t('文件', 'File'),
            t('格式', 'Format'),
            t('输出 / 状态', 'Output / status'),
        )
        self._apply_media_type('video')
        self._set_display('#size-row', False)   # 自定义分辨率输入默认隐藏
        self.theme = self._theme_name
        self._refresh_theme_label()
        if not self._smoke:
            # 预设 / 历史都是磁盘 I/O：放后台线程加载，完成后回填界面（不卡启动）
            self._presets_job()
            self._history_job()
        self._log_handler = attach_tui_log_handler(
            self._on_log_record, record_filter=self._keep_log_record)
        if self._muted_console is None:
            self._muted_console = mute_console_logging()
        # 回放挂载前缓存的后台事件（初始化日志等）
        self._mounted = True
        pending, self._pending_events = self._pending_events, []
        for kind, args in pending:
            self._apply_event(kind, *args)
        if not self._smoke:
            self._init_runtime()

    def on_unmount(self) -> None:
        """退出前：清理子进程、摘下日志 handler、恢复控制台闸门"""
        self._shutting_down = True
        self._mounted = False
        self._pending_events.clear()
        # 退出时让 winget 安装任务尽快终止（取消事件由 ffmpeg_setup 轮询）
        self._install_cancel_event.set()
        # converter.cleanup() 现在只 terminate/kill、不 wait（Popen 由持有它的
        # 工作线程 finally 回收），所以 UI 线程直接调用不会阻塞退出。
        if self.converter is not None:
            try:
                self.converter.cleanup()
            except (OSError, RuntimeError):
                logger.warning('退出时清理转换器失败', exc_info=True)
        detach_tui_log_handler(self._log_handler)
        self._log_handler = None
        restore_console_logging(self._muted_console)
        self._muted_console = None

    # ---------------- 线程桥接（UI 更新的唯一入口） ----------------

    def _events(self) -> Events:
        """
        构造工作线程使用的事件回调集合

        所有回调都指向 :meth:`_post`，由它决定直调（已在 UI 线程）还是
        ``call_from_thread``（后台线程）。业务层因此不需要知道 Textual 的存在。

        Returns:
            Events: 事件集合
        """
        return Events(
            log=lambda level, message: self._post('log', level, message),
            progress=lambda line: self._post('progress', line),
            progress_pct=lambda percent: self._post('pct', percent),
            eta=lambda text: self._post('eta', text),
            phase=lambda phase: self._post('phase', phase),
            task_done=lambda task_id, path, ok: self._post('task_done', task_id, path, ok),
            all_done=lambda done, total: self._post('all_done', done, total),
        )

    def _post(self, kind: str, *args) -> None:
        """
        工作线程 → UI 线程的投递入口

        Args:
            kind: 事件类型（log / progress / pct / eta / phase / task_done / all_done / log_line）
            *args: 事件参数
        """
        if kind in ('progress', 'pct', 'eta'):
            # 进度行可能每秒几十条；不节流会让 UI 线程忙于 call_from_thread。
            # 100% 必须放行，否则进度条可能停在 99%。
            # 时间戳按 kind 分别计时：同一条 FFmpeg 输出会依次触发
            # progress / pct / eta，共用时间戳会让 pct 与 eta 永远被丢弃
            # （表现为进度条整场停 0、ETA 不显示）。
            # 批量 2 个 worker 并发投递：时间戳读写必须在锁内完成；被节流掉的
            # 事件记入 _pending_progress，任务结束由 _flush_pending_progress 补发。
            done = kind == 'pct' and args and int(args[0]) >= 100
            now = time.monotonic()
            with self._progress_lock:
                if not done and now - self._last_progress_post.get(kind, 0.0) < 0.1:
                    self._pending_progress[kind] = (kind, args)
                    return
                self._last_progress_post[kind] = now
                self._pending_progress.pop(kind, None)
        if threading.get_ident() == getattr(self, '_thread_id', None):
            self._apply_event(kind, *args)
            return
        self._deliver(self._apply_event, kind, *args)

    def _reset_progress_throttle(self) -> None:
        """任务开始时清空节流时间戳与待补发事件（避免跨任务相互抑制）"""
        with self._progress_lock:
            self._last_progress_post.clear()
            self._pending_progress.clear()

    def _flush_pending_progress(self) -> None:
        """任务结束（UI 线程）：补发被 100ms 窗口节流掉的最后一条进度 / ETA"""
        with self._progress_lock:
            pending = list(self._pending_progress.values())
            self._pending_progress.clear()
        for pending_kind, pending_args in pending:
            self._apply_event(pending_kind, *pending_args)

    def _deliver(self, callback, *args) -> None:
        """
        把后台线程的结果安全地投递到 UI 线程

        应用正在退出时 Textual 的事件循环可能已关闭，此时投递失败属于正常
        情况，记 debug 日志即可，绝不能让工作线程崩溃。

        Args:
            callback: 在 UI 线程执行的回调
            *args: 回调参数
        """
        try:
            self.call_from_thread(callback, *args)
        except (RuntimeError, AttributeError, asyncio.CancelledError):
            logger.debug('后台结果投递失败（应用可能已退出）')
        except Exception:  # noqa: BLE001 - UI 回调异常不能让工作线程崩溃
            logger.error('后台结果投递异常', exc_info=True)

    def _on_log_record(self, line: str) -> None:
        """
        logging 桥接回调（可能来自任意线程）

        Args:
            line: 已格式化的日志文本
        """
        self._post('log_line', line)

    @staticmethod
    def _keep_log_record(record: logging.LogRecord) -> bool:
        """
        logging 桥接过滤器：core 的中文 GPU 状态日志不进面板

        core 的 GPU 结论/建议是中文单语（GUI 直接展示，是正确的）。TUI 用
        :meth:`_write_gpu_report` 输出中英成对版本，因此这里把同一批日志从
        logging 通道也滤掉：界面只出现一段结论，英文界面不出现成段中文。
        日志文件（``history/converter.log``）不受影响，排障信息不丢。

        Args:
            record: logging 记录

        Returns:
            bool: True 表示保留，False 表示丢弃
        """
        try:
            message = record.getMessage()
        except (TypeError, ValueError):
            return True
        text = str(message)
        if is_core_gpu_log(text):
            return False
        # 失败诊断块（返回码 + 完整命令 + FFmpeg 输出尾部）是写给
        # history/converter.log 排障用的；面板已有简洁的「转换失败: 原因」
        # 与错误行，不必把整块重复刷进界面。
        # 另外：core 对「转换成功」同时走 on_log 与 logger.info，permission
        # 通道（TUILogHandler）会再进一次面板 → 面板重复「转换成功」。取消同理。
        if (text.startswith('转换失败\n')
                or text.startswith('FFmpeg 执行超时，强制终止')
                or text.startswith('转换成功')
                or text.startswith('转换已取消')):
            return False
        # 英文界面下丢掉无法翻译的 core 中文日志，避免面板里中英混杂；
        # 原文仍然写进 history/converter.log。
        if localize_core_log(text) is None:
            return False
        return True

    def _apply_event(self, kind: str, *args) -> None:
        """
        在 UI 线程应用一条工作线程事件

        Args:
            kind: 事件类型
            *args: 事件参数
        """
        if self._shutting_down:
            # 已退出 / 正在退出：丢弃事件，不再缓存（长任务日志不会无界增长）
            return
        if not self._mounted:
            # 挂载前的初始化事件（FFmpeg 版本 / GPU 检测）不能丢，先缓存后回放
            self._pending_events.append((kind, args))
            return
        if kind == 'log':
            level, message = args
            self._apply_log_message(str(level), str(message))
        elif kind == 'log_line':
            self._write_log(str(args[0]))
        elif kind == 'progress':
            # 批量 2 个 worker 的原始进度行会互相穿插：批量期间只看汇总进度条
            if self._mode == 'single':
                self._set_text('#ffmpeg-line', str(args[0])[:160])
        elif kind == 'pct':
            if self._mode == 'single':
                self._progress_bar().update(progress=max(0, min(100, int(args[0]))))
        elif kind == 'eta':
            if self._mode == 'single':
                text = str(args[0])
                self._set_text('#eta', t(f'预计剩余: {text}', f'ETA: {text}') if text else '')
        elif kind == 'phase':
            self._set_text('#phase', phase_label(str(args[0])))
        elif kind == 'task_done':
            self._on_task_done(int(args[0]), str(args[1]), args[2])
        elif kind == 'all_done':
            self._on_batch_all_done(int(args[0]), int(args[1]))

    # ---------------- 后台动作（@work(thread=True)） ----------------

    @work(thread=True, exit_on_error=False)
    def _init_runtime(self) -> None:
        """后台：定位 FFmpeg、检测 GPU（不阻塞界面启动）"""
        result: Dict = {'ok': False, 'ffmpeg': None, 'gpu_type': None,
                        'gpu_name': '', 'error': ''}
        try:
            result = bootstrap(self.converter, self._events())
        except Exception:  # noqa: BLE001 - 初始化失败不能拖垮 TUI
            logger.error('TUI 初始化异常', exc_info=True)
            # 带上 error 字段：异常不能伪装成「没找到 FFmpeg」去弹安装询问
            result = {'ok': False, 'ffmpeg': None, 'gpu_type': None,
                      'gpu_name': '', 'error': 'init-exception'}
        self._deliver(self._on_runtime_ready, result)

    @work(thread=True, exit_on_error=False)
    def _probe_job(self, path: str) -> None:
        """后台：读取媒体文件信息（异常回报失败并复位 UI）"""
        try:
            if not self.converter.ffmpeg_path:
                # 不要在后台线程重跑 converter.init()：它会重做 GPU 探测并与
                # 转换线程共用同一个 MediaConverter；未就绪交给 probe_file 报 not-ready
                info = {'valid': False, 'reason': 'not-ready'}
            else:
                info = probe_file(self.converter, path)
        except Exception:  # noqa: BLE001 - 工作线程必须回报结果，避免界面卡在「正在读取」
            logger.error('读取媒体信息工作线程异常', exc_info=True)
            info = {'valid': False, 'reason': 'probe-failed'}
        self._deliver(self._on_probe_done, path, info)

    @work(thread=True, exit_on_error=False)
    def _convert_job(self, request: ConvertRequest) -> None:
        """后台：执行单文件转换"""
        try:
            success = run_conversion(self.converter, request, self._events())
        except Exception:  # noqa: BLE001 - 工作线程必须回报结果
            logger.error('转换工作线程异常', exc_info=True)
            success = False
        self._deliver(self._on_convert_done, success, request)

    @work(thread=True, exit_on_error=False)
    def _batch_job(self, requests: Sequence[ConvertRequest]) -> None:
        """后台：执行批量转换"""
        try:
            success_count, total = run_batch(
                self.converter, requests, self._events(),
                on_queue=lambda queue: self._deliver(self._set_batch_queue, queue),
            )
        except Exception:  # noqa: BLE001 - 工作线程必须回报结果
            logger.error('批量工作线程异常', exc_info=True)
            success_count, total = 0, len(requests)
        self._deliver(self._on_batch_done, success_count, total)

    @work(thread=True, exit_on_error=False)
    def _cancel_job(self) -> None:
        """后台：终止 FFmpeg 子进程。

        ``MediaConverter.cleanup()`` 现在只 terminate/kill、不 wait（Popen 由持有
        它的工作线程 finally 回收）；这里仍走后台线程，保持取消动作不占用 UI
        线程，也避免正常取消与强制退出路径互相等待。
        """
        try:
            self.converter.cleanup()
        except (OSError, RuntimeError):
            logger.error('取消任务时清理失败', exc_info=True)

    @work(thread=True, exit_on_error=False)
    def _cancel_batch_queue_job(self, queue) -> None:
        """后台：取消批量队列（同时置位队列取消事件并终止 FFmpeg）。"""
        try:
            queue.cancel()
        except (OSError, RuntimeError):
            logger.error('取消批量队列失败', exc_info=True)

    @work(thread=True, exit_on_error=False)
    def _detect_crop_job(self, path: str) -> None:
        """后台：黑边检测（异常回报 None，避免界面卡在「正在检测黑边」）"""
        try:
            result = detect_crop(self.converter, path)
        except Exception:  # noqa: BLE001 - 工作线程必须回报结果
            logger.error('黑边检测工作线程异常', exc_info=True)
            result = None
        self._deliver(self._on_crop_detected, path, result)

    # ---------------- 初始化结果 ----------------

    def _on_runtime_ready(self, result: Dict) -> None:
        """初始化完成：更新状态与日志；缺 FFmpeg 时按需弹一次安装询问（UI 线程）"""
        self._runtime_ready = bool(result.get('ok'))
        if result.get('ok'):
            source = result.get('source')
            source_text = ffmpeg_source_label(source) if source else ''
            gpu_name, gpu_usable = self._gpu_summary(result)
            # 硬件编码可用时默认开启 GPU 加速（用户仍可在界面手动关闭）
            self._set_switch('#use-gpu', gpu_usable)
            if gpu_usable:
                self._set_text('#phase', t(
                    '就绪 · {src} · GPU: {name}', 'Ready · {src} · GPU: {name}',
                    src=source_text, name=gpu_name))
            elif gpu_name:
                # 有显卡但硬件编码不可用：明确写出型号，避免用户以为没识别到显卡
                self._set_text('#phase', t(
                    '就绪 · {src} · CPU 模式（检测到 {name}，硬件编码不可用）',
                    'Ready · {src} · CPU mode (detected {name}; hardware encoding unavailable)',
                    src=source_text, name=gpu_name))
            else:
                self._set_text('#phase', t(
                    '就绪 · {src} · CPU 模式', 'Ready · {src} · CPU mode', src=source_text))
            self._write_log(t(
                'FFmpeg 初始化完成（来源: {src}）: {path}',
                'FFmpeg initialized (source: {src}): {path}',
                src=source_text, path=result.get('ffmpeg') or '?',
            ))
            self._write_gpu_report(result)
            self._maybe_auto_check_update()
            return

        error = str(result.get('error') or '').strip()
        if error:
            # 初始化异常 ≠ 未找到 FFmpeg：不能误报「未找到」并弹 winget 安装询问
            self._set_text('#phase', t(
                '初始化失败 — 请查看日志', 'Initialization failed — see the log'))
            self.notify(
                t('FFmpeg 初始化异常，请查看日志',
                  'FFmpeg initialization failed; see the log'),
                severity='error',
                title=t('初始化失败', 'Initialization failed'),
            )
            self._maybe_auto_check_update()
            return

        self._set_text('#phase', self._ffmpeg_missing_text())
        self.notify(
            t('未找到 FFmpeg，转换不可用', 'FFmpeg not found; conversion unavailable'),
            severity='error',
            title=t('初始化失败', 'Initialization failed'),
        )
        self._maybe_prompt_install()
        self._maybe_auto_check_update()

    def _ffmpeg_missing_text(self) -> str:
        """
        「未找到 FFmpeg」的阶段文案（Windows 提示可自动安装，其它平台提示先安装）

        Returns:
            str: 当前语言的阶段文案
        """
        if auto_install_supported():
            return t(
                '未找到 FFmpeg — 可自动安装或手动放置 {exe}',
                'FFmpeg not found — auto-install or place {exe} next to the app',
                exe=pc.FFMPEG_EXE,
            )
        return t(
            '未找到 FFmpeg — 请先安装（见日志中的命令）',
            'FFmpeg not found — install it first (see the command in the log)',
        )

    # ---------------- 自动检查更新 ----------------

    def _maybe_auto_check_update(self) -> None:
        """初始化完成后按「平台支持 + 设置开关」静默检查更新（每次启动一次）"""
        if self._auto_check_started:
            return
        if not updater.should_auto_check(self._update_settings):
            return
        self._auto_check_started = True
        self._auto_update_job()

    @work(thread=True, exit_on_error=False)
    def _auto_update_job(self) -> None:
        """后台：检查更新（失败静默，只写 debug 日志）"""
        try:
            result = updater.check_for_update(current_version=APP_VERSION)
        except Exception:  # noqa: BLE001 - 自动检查失败不能拖垮 TUI
            logger.debug('自动检查更新异常', exc_info=True)
            return
        self._deliver(self._on_auto_update_result, result)

    def _on_auto_update_result(self, result: object) -> None:
        """自动检查结果（UI 线程）：空闲时弹更新窗，否则降级为通知"""
        if not isinstance(result, updater.UpdateCheckResult):
            return
        if not result.ok:
            # 失败也记一次「尝试」：6 小时节流据此生效
            self._update_settings.mark_attempted()
            if getattr(result, 'rate_limited', False):
                # GitHub API 限流：暂停一段时间的自动检查，避免反复撞限流
                self._update_settings.defer_auto_check(updater.RATE_LIMIT_BACKOFF)
                logger.info(
                    '自动检查更新被 GitHub 限流，已暂停自动检查 %s 分钟',
                    updater.RATE_LIMIT_BACKOFF // 60)
            logger.debug('自动检查更新失败: %s', result.error)
            return
        self._update_settings.mark_checked()
        if not result.update_available or result.latest is None:
            return
        version = result.latest_version
        if self._update_settings.is_ignored(version):
            return
        if version in self._notified_versions:
            return
        self._notified_versions.add(version)
        if self._can_prompt_update():
            self.push_screen(UpdateModal(result, self._update_settings, self._build_info))
            return
        self.notify(
            t('发现新版本 {v}，按 F1 查看', 'New version {v} found; press F1', v=version),
            severity='information',
            title=t('更新', 'Updates'),
            timeout=10,
        )

    def _can_prompt_update(self) -> bool:
        """
        当前是否适合直接弹更新窗

        其它模态窗开着 / 正在转换 / 正在安装 FFmpeg 时只能降级为通知，
        避免打断已有流程。

        Returns:
            bool: True 表示可以推 UpdateModal
        """
        return bool(
            len(self.screen_stack) <= 1
            and not self._busy
            and not self._installing_ffmpeg
        )

    def _mark_update_skipped(self, version: object) -> None:
        """
        会话级去重：同一版本本次会话不再自动提醒（「下次再说」/ Esc）

        Args:
            version: 版本号
        """
        text = str(version or '').strip()
        if text:
            self._notified_versions.add(text)

    @staticmethod
    def _gpu_summary(result: Dict) -> Tuple[str, bool]:
        """
        从 bootstrap 结果提取显卡展示名与「硬件编码是否可用」

        优先用 core 新增的 ``gpu_status``（``hardware_name`` / ``usable``），
        旧字段 ``gpu_type`` / ``gpu_name`` 作为回退（core 尚未落地时同样可用）。

        Args:
            result: :func:`tui.worker.bootstrap` 的返回值

        Returns:
            Tuple[str, bool]: (显卡展示名, 硬件编码是否可用)；无显卡时名称为空串
        """
        status = result.get('gpu_status')
        data = status if isinstance(status, dict) else {}
        name = str(data.get('hardware_name') or '').strip()
        if not name:
            name = str(result.get('gpu_name') or '').strip()
        usable = bool(data.get('usable')) or bool(result.get('gpu_type'))
        if not name and usable:
            hardware_type = str(
                data.get('hardware_type') or result.get('gpu_type') or '').strip()
            if hardware_type.lower() in ('apple', 'videotoolbox', 'vaapi'):
                # 新平台（macOS VideoToolbox / Linux VAAPI）：按厂商 + 编码器家族
                # 给出可读标签（如 Apple (VideoToolbox)），encoder 未知时兜底 GPU
                name = gpu_display_label(data)
            else:
                name = hardware_type.upper()
        return name, usable

    def _write_gpu_report(self, result: Dict) -> None:
        """
        把 GPU 硬件编码状态写进日志面板

        - 硬件编码可用 → INFO 一行结论；
        - 检测到显卡但不可用 → WARNING 结论 + 逐行可执行建议；
        - 没有可用显卡 → INFO 一行「使用 CPU 编码」。

        core 自己输出的中文 GPU 结论/建议已被过滤（见 :func:`is_core_gpu_log`），
        因此面板里同一结论只会出现这一段；文案一律取 :mod:`tui.worker` 里的
        中英成对结果按当前语言选择，不把中文 message 塞进英文界面。

        Args:
            result: :func:`tui.worker.bootstrap` 的返回值
        """
        status = result.get('gpu_status')
        if not isinstance(status, dict) or not status:
            return
        message_zh, message_en = gpu_status_message(status)
        hardware_type = str(status.get('hardware_type') or '').strip().lower()
        encoder = str(status.get('encoder') or '').strip()
        if bool(status.get('usable')) or not hardware_type:
            # 可用 / 无硬件：一行 INFO 即可（无硬件属正常回退 CPU，不吓用户）
            self._write_log_level('info', t(message_zh, message_en))
            # 新平台（macOS VideoToolbox / Linux VAAPI）额外显示实际编码器，
            # 便于对照 FFmpeg 选择；Windows 不追加，保持既有日志逐字不变。
            if encoder and hardware_type in ('apple', 'videotoolbox', 'vaapi'):
                self._write_log(t(
                    '硬件编码器: {encoder}', 'Hardware encoder: {encoder}',
                    encoder=encoder,
                ))
            return
        self._write_log_level('warning', t(message_zh, message_en))
        for advice_zh, advice_en in gpu_advice_pairs(status):
            self._write_log(f'  · {t(advice_zh, advice_en)}')

    def _maybe_prompt_install(self) -> None:
        """缺 FFmpeg 时询问是否安装（本机 + 内置都没有、且从未问过）

        询问窗按平台渲染：Windows 提供 winget 自动安装；Linux / macOS 只展示
        包管理器命令。已经问过时只把可复制命令写进日志面板，不再打扰用户。

        ``should_prompt_install()`` 内含 ``shutil.which`` + 状态文件读取，
        ``manual_install_hint()`` 也会探测包管理器：统一放后台线程判定。
        """
        if self._install_prompt_pending or self._shutting_down:
            return
        self._install_prompt_pending = True
        self._install_prompt_job()

    @work(thread=True, exit_on_error=False)
    def _install_prompt_job(self) -> None:
        """后台：判定是否需要弹安装询问（并先落盘「已询问」）"""
        prompt = False
        hint = ''
        try:
            prompt = bool(should_prompt_install())
        except Exception:  # noqa: BLE001 - 探测失败按「不弹窗」处理
            logger.error('判定 FFmpeg 安装询问失败', exc_info=True)
        if prompt:
            try:
                # 打开询问前先落盘「已询问」，保证只提醒一次（即使用户直接关窗）
                mark_install_prompted('asked')
            except Exception:  # noqa: BLE001 - 记录状态失败不阻止询问
                logger.warning('记录 FFmpeg 安装询问状态失败', exc_info=True)
        else:
            try:
                hint = manual_install_hint()
            except (OSError, RuntimeError, ValueError):
                hint = ''
        self._deliver(self._on_install_prompt_checked, prompt, hint)

    def _on_install_prompt_checked(self, prompt: bool, hint: str) -> None:
        """安装询问判定结果（UI 线程）"""
        self._install_prompt_pending = False
        if self._shutting_down or not self._mounted:
            return
        if not prompt:
            if hint:
                self._write_log(t('可手动安装: {cmd}', 'Install manually: {cmd}', cmd=hint))
            return
        self.push_screen(InstallFFmpegModal(), self._on_install_decided)

    def _on_install_decided(self, choice: Optional[str]) -> None:
        """安装询问结果（UI 线程）"""
        if choice == 'install':
            mark_install_prompted('install')
            self._start_ffmpeg_install()
            return
        mark_install_prompted('skipped')
        # Windows 保持原有提示文案；Linux / macOS 额外给出可复制的安装命令
        self._write_log(t(
            '已跳过自动安装；可稍后手动安装或把 {exe} 放到程序目录',
            'Auto-install skipped; install FFmpeg manually or put {exe} next to the app',
            exe=pc.FFMPEG_EXE,
        ))
        if not pc.IS_WINDOWS:
            hint = manual_install_hint()
            if hint:
                self._write_log(t('可手动安装: {cmd}', 'Install manually: {cmd}', cmd=hint))

    def _start_ffmpeg_install(self) -> None:
        """启动应用内安装（UI 线程只置状态并派发后台任务）

        Windows 通过 winget 后台安装；其它平台不支持应用内自动安装，这里
        拒绝启动并给出可复制的包管理器命令（绝不代跑 sudo）。
        """
        if not auto_install_supported():
            hint = manual_install_hint()
            self._write_log(t(
                '当前平台不支持应用内自动安装 FFmpeg，请用系统包管理器安装',
                'In-app FFmpeg installation is not supported on this platform; '
                'use your system package manager',
            ))
            if hint:
                self._write_log(t('可手动安装: {cmd}', 'Install manually: {cmd}', cmd=hint))
            self.notify(
                t('当前平台不支持应用内自动安装，请手动安装 FFmpeg',
                  'In-app installation is not supported on this platform; '
                  'install FFmpeg manually'),
                severity='warning',
                title=t('提示', 'Notice'),
            )
            return
        if self._installing_ffmpeg:
            self._warn(t('FFmpeg 正在安装中，请稍候', 'FFmpeg installation is already running'))
            return
        self._installing_ffmpeg = True
        self._force_quit_at = 0.0
        self._install_cancel_event.clear()
        self._set_text('#phase', phase_label('install'))
        self._write_log(t('开始通过 winget 安装 FFmpeg…', 'Installing FFmpeg via winget…'))
        self.query_one('#tabs', TabbedContent).active = 'pane-log'
        self._install_ffmpeg_job()

    @work(thread=True, exit_on_error=False)
    def _install_ffmpeg_job(self) -> None:
        """后台：winget 安装 FFmpeg 并重新初始化"""
        try:
            result = install_ffmpeg(
                self.converter, self._events(), cancel=self._install_cancel_event)
        except Exception:  # noqa: BLE001 - 工作线程必须回报结果
            logger.error('安装 FFmpeg 工作线程异常', exc_info=True)
            result = {'ok': False, 'installed': False, 'ffmpeg': None,
                      'source': None, 'gpu_type': None, 'gpu_name': '',
                      'cancelled': self._install_cancel_event.is_set()}
        self._deliver(self._on_install_finished, result)

    def _on_install_finished(self, result: Dict) -> None:
        """安装结束：成功则直接进入就绪状态，失败给出可操作提示"""
        self._installing_ffmpeg = False
        self._force_quit_at = 0.0
        if result.get('installed') and result.get('ok'):
            self.notify(t('FFmpeg 安装完成', 'FFmpeg installed'),
                        title=t('完成', 'Done'))
            self._on_runtime_ready(result)
            return

        if result.get('cancelled'):
            if not self._runtime_ready:
                self._set_text('#phase', self._ffmpeg_missing_text())
            self.notify(t('已取消 FFmpeg 安装', 'FFmpeg installation cancelled'),
                        severity='warning', title=t('已取消', 'Cancelled'))
            return

        if result.get('installed'):
            message = t('FFmpeg 已安装但仍无法初始化，详见日志',
                        'FFmpeg was installed but failed to initialize; see the log')
        else:
            message = t('自动安装失败，请手动安装或把 {exe} 放到程序目录',
                        'Auto-install failed; install manually or put {exe} next to the app',
                        exe=pc.FFMPEG_EXE)
        self._set_text('#phase', self._ffmpeg_missing_text())
        self.notify(message, severity='error', title=t('安装失败', 'Install failed'))
        hint = manual_install_hint()
        if hint:
            self._write_log(t('可手动安装: {cmd}', 'Install manually: {cmd}', cmd=hint))

    # ---------------- 用户动作 ----------------

    def action_probe(self) -> None:
        """读取输入文件信息（i / 回车）"""
        if self._reject_when_modal():
            return
        if not self._ensure_idle():
            return
        if not self._runtime_ready:
            self._warn(t('FFmpeg 不可用，请先安装或把 {exe} 放到程序目录',
                         'FFmpeg is unavailable; install it or put {exe} next to the app',
                         exe=pc.FFMPEG_EXE))
            return
        path = self._input_path()
        if not path:
            self._warn(t('请先填写输入文件路径', 'Please enter an input file path first'))
            return
        if not Path(path).is_file():
            self._warn(t('文件不存在: {path}', 'File not found: {path}', path=path))
            return
        self._set_text('#phase', phase_label('probe'))
        self._probe_job(path)

    def action_convert(self) -> None:
        """开始单文件转换（c）"""
        if self._reject_when_modal():
            return
        if not self._ensure_idle():
            return
        request = self._build_request()
        if request is None:
            return

        self._pending_request = request
        target = output_path(request)
        if Path(target).exists():
            self.push_screen(OverwriteModal(target), self._on_overwrite_decided)
            return
        self._start_convert(request, target)

    def _on_overwrite_decided(self, choice: Optional[str]) -> None:
        """覆盖确认结果（UI 线程）"""
        if not self._ensure_idle():
            return
        request = self._pending_request
        self._pending_request = None
        if request is None or not choice or choice == 'cancel':
            return
        target = output_path(request)
        if choice == 'rename':
            target = unique_path(target)
        self._start_convert(request, target)

    def _start_convert(self, request: ConvertRequest, target: str) -> None:
        """真正启动转换（UI 线程，仅置状态并派发后台任务）"""
        self._pending_request = None
        request.output_file = target
        self._mode = 'single'
        self._cancel_requested = False
        self._cancelling = False
        self._force_quit_at = 0.0
        # 取消授权必须在 UI 线程、派发 worker 之前完成：放到后台线程里会
        # clear 掉用户在这段窗口期按下的取消（x 键可能被吞掉）。
        self.converter.reset_cancellation()
        # 节流时间戳跨任务重置，避免上一任务末尾的时间戳压住新任务首个进度
        self._reset_progress_throttle()
        self._busy = True
        self._set_running(True)
        self.query_one('#tabs', TabbedContent).active = 'pane-log'
        self._progress_bar().update(total=100, progress=0)
        self._set_text('#phase', phase_label('convert'))
        self._set_text('#eta', '')
        self._set_text('#ffmpeg-line', '')
        # 运行期可能仍有模块被延迟导入并新建 logger，这里补齐面板桥接
        ensure_tui_log_handler(self._log_handler)
        self._convert_job(request)

    def action_cancel(self) -> None:
        """取消当前任务（x）"""
        if self._installing_ffmpeg:
            # 安装中：置位取消事件，winget 由 core.ffmpeg_setup 终止进程树
            if self._install_cancel_event.is_set():
                self._warn(t('正在取消 FFmpeg 安装，请稍候',
                             'Cancelling the FFmpeg installation, please wait'))
                return
            self._install_cancel_event.set()
            self._write_log(t('已请求取消 FFmpeg 安装，正在终止 winget…',
                              'Cancellation requested, stopping winget…'))
            return
        if not self._busy:
            self._warn(t('当前没有正在进行的任务', 'No task is running'))
            return
        if self._cancelling:
            # 取消可叠加会让多个 @work 线程重复 cleanup()；只派发一次
            self._write_log(t('取消进行中，请稍候…',
                              'Cancellation is already in progress…'))
            return
        self._cancelling = True
        self._cancel_requested = True
        self._write_log(t('已请求取消，正在终止 FFmpeg…',
                          'Cancellation requested, stopping FFmpeg…'))
        # 批量任务必须同时取消队列：暂停中的队列需要置位 _cancel_event 并唤醒
        # 等待线程，否则 ThreadPoolExecutor 退出时会一直等它们。
        if self._mode == 'batch' and self._batch_queue is not None:
            self._cancel_batch_queue_job(self._batch_queue)
        else:
            self._cancel_job()

    def action_batch(self) -> None:
        """批量转换（b）"""
        if self._reject_when_modal():
            return
        if not self._ensure_idle():
            return
        form = self._collect_form()
        if not form['format']:
            self._warn(t('请先选择输出格式', 'Please choose an output format first'))
            return
        self.push_screen(BatchModal(), self._on_batch_text)

    def _on_batch_text(self, text: Optional[str]) -> None:
        """批量文本 → 请求列表（UI 线程）"""
        if not text or not text.strip():
            return
        if not self._ensure_idle():
            return
        form = self._collect_form()
        output_dir, invalid_dir = self._resolve_output_dir(form['output_dir'])
        if invalid_dir:
            self._warn(t('输出目录无效，将使用源文件目录',
                         'Invalid output directory; the source folder will be used'))
        requests, invalid = batch_requests_from_text(
            text, form['media_type'], form['format'], form['options'], output_dir
        )
        for path in invalid:
            self._write_log(t(f'跳过无效路径: {path}', f'Skipped invalid path: {path}'))
        if not requests:
            self.notify(t('没有可转换的文件', 'No convertible files found'),
                        severity='error', title=t('批量转换', 'Batch'))
            return
        self._mode = 'batch'
        self._busy = True
        self._cancel_requested = False
        self._cancelling = False
        self._force_quit_at = 0.0
        # 同 _start_convert：授权放在 UI 线程，避免后台线程 clear 掉取消
        self.converter.reset_cancellation()
        self._reset_progress_throttle()
        self._batch_total = len(requests)
        self._batch_done = 0
        self._batch_queue = None
        self._batch_paused = False
        self._set_running(True)
        self.query_one('#tabs', TabbedContent).active = 'pane-log'
        self._progress_bar().update(total=self._batch_total, progress=0)
        self._set_text('#phase', phase_label('batch'))
        self._set_text('#eta', '')
        self._set_text('#ffmpeg-line', '')
        ensure_tui_log_handler(self._log_handler)
        self._batch_job(requests)

    def action_preview(self) -> None:
        """预览 FFmpeg 命令（p）"""
        if self._reject_when_modal():
            return
        request = self._build_request()
        if request is None:
            return
        command = command_preview(self.converter, request)
        if not command:
            self.notify(t('无法构建命令，请检查参数', 'Cannot build the command; check the options'),
                        severity='error', title=t('预览失败', 'Preview failed'))
            return
        text = pc.shell_join(command)
        self.push_screen(CommandModal(text))

    def action_detect_crop(self) -> None:
        """检测黑边并填充裁剪参数（d）"""
        if self._reject_when_modal():
            return
        if not self._ensure_idle():
            return
        path = self._input_path()
        if not path or not Path(path).is_file():
            self._warn(t('请先选择一个视频文件', 'Please choose a video file first'))
            return
        if media_type_of(path) != 'video':
            self._warn(t('黑边检测仅支持视频文件', 'Crop detection only supports video files'))
            return
        if not self._runtime_ready or not self.converter.ffmpeg_path:
            self._warn(t('FFmpeg 尚未就绪，无法检测', 'FFmpeg is not ready yet'))
            return
        self._set_text('#phase', phase_label('crop'))
        self._detect_crop_job(path)

    def action_focus_filter(self) -> None:
        """聚焦结果过滤框（f）"""
        if self._reject_when_modal():
            return
        self.query_one('#tabs', TabbedContent).active = 'pane-result'
        self.query_one('#filter', Input).focus()

    def action_refresh_history(self) -> None:
        """刷新历史记录（r）"""
        if self._reject_when_modal():
            return
        # 读历史文件是磁盘 I/O：后台读取，完成后再回填并通知
        self._history_job(notify_done=True)

    def action_replay_history(self) -> None:
        """把结果表中选中的历史记录还原到左侧表单（Ctrl+R）。"""
        if self._reject_when_modal():
            return
        try:
            table = self.query_one('#results', DataTable)
        except NoMatches:
            return
        row = table.cursor_row
        record = None
        if 0 <= row < len(self._visible_records):
            record = self._visible_records[row]
        if not isinstance(record, dict):
            self._warn(t('请先在结果表中选择一条历史记录',
                         'Select a history row in the results table first'))
            return
        self._apply_record(record)
        self.notify(t('已回放历史参数: {name}', 'Replayed history: {name}',
                      name=Path(str(record.get('file') or '')).name),
                    title=t('历史记录', 'History'))

    def action_toggle_theme(self) -> None:
        """在终端明 / 暗主题之间切换（t），并持久化偏好。"""
        if self._reject_when_modal():
            return
        self._theme_name = (
            THEME_LIGHT if self._theme_name == THEME_DARK else THEME_DARK)
        self.theme = self._theme_name
        _save_theme_pref(self._theme_name)
        self._refresh_theme_label()
        self.notify(
            t('已切换到{name}主题', 'Switched to the {name} theme',
              name=t('浅色', 'light') if self._theme_name == THEME_LIGHT
              else t('深色', 'dark')),
            title=t('主题', 'Theme'),
        )

    def _refresh_theme_label(self) -> None:
        try:
            button = self.query_one('#btn-theme', Button)
        except NoMatches:
            return
        button.label = (
            t('切换主题 (t) · 浅色', 'Toggle theme (t) · Light')
            if self._theme_name == THEME_LIGHT
            else t('切换主题 (t) · 深色', 'Toggle theme (t) · Dark')
        )

    def action_toggle_pause(self) -> None:
        """暂停 / 恢复批量队列（z）。"""
        if self._reject_when_modal():
            return
        if self._mode != 'batch' or self._batch_queue is None:
            self._warn(t('当前没有可暂停的批量队列',
                         'There is no batch queue to pause'))
            return
        if self._batch_paused:
            self._batch_queue.resume()
            self._batch_paused = False
            self._set_text('#phase', phase_label('batch'))
        else:
            self._batch_queue.pause()
            self._batch_paused = True
            self._set_text('#phase', t(
                '批量队列已暂停（当前任务完成后不再启动新任务）',
                'Batch queue paused (no new tasks start until resumed)'))
        self._update_pause_button()

    def _set_batch_queue(self, queue) -> None:
        """工作线程创建队列后回填引用（UI 线程）。"""
        if self._mode != 'batch':
            return
        self._batch_queue = queue
        self._batch_paused = queue.is_paused() if queue is not None else False
        # 队列创建前用户已按 x：此时 action_cancel 因为拿不到 _batch_queue
        # 只调了 converter.cleanup()，队列自身的取消标志还没置位。必须补上，
        # 否则队列会继续提交任务（converter 虽已拒绝，但状态会被显示成失败）。
        if self._cancel_requested and queue is not None:
            queue.cancel()
            self._batch_paused = False
        self._update_pause_button()

    def _update_pause_button(self) -> None:
        try:
            button = self.query_one('#btn-pause', Button)
        except NoMatches:
            return
        active = self._mode == 'batch' and self._batch_queue is not None
        button.disabled = not active
        if self._batch_paused:
            button.label = t('恢复队列 (z)', 'Resume queue (z)')
        else:
            button.label = t('暂停队列 (z)', 'Pause queue (z)')

    # ---------------- 参数预设 ----------------

    def _refresh_presets(self, *, reload: bool = False) -> None:
        """刷新当前媒体类型的预设下拉框（默认用内存缓存，不做磁盘 I/O）。

        Args:
            reload: True 时同步重读预设文件（仅用户保存 / 导入后的显式刷新用）
        """
        if reload:
            self._all_presets = self._load_presets_from_disk()
            self._presets_loaded = True
        try:
            selector = self.query_one('#preset-scheme', Select)
        except NoMatches:
            return
        self._preset_choices = preset_store.presets_for(
            self._media_type, presets=self._all_presets)
        if not self._preset_choices:
            selector.set_options([(t('（暂无预设）', '(no presets)'), '')])
            selector.value = ''
            return
        options = []
        for index, record in enumerate(self._preset_choices):
            name = str(record.get('name') or '')
            fmt = str(record.get('format') or '')
            label = f'{name} ({fmt.upper()})' if fmt else name
            options.append((label, str(index)))
        selector.set_options(options)
        selector.value = '0'

    def _load_presets_from_disk(self) -> List[Dict]:
        """读取预设文件（阻塞 I/O；只在后台线程或显式 reload 时调用）"""
        try:
            return list(preset_store.load_presets())
        except (OSError, ValueError, TypeError, RecursionError) as exc:
            logger.warning('读取预设文件失败: %s', exc)
            return []

    @work(thread=True, exit_on_error=False)
    def _presets_job(self) -> None:
        """后台：加载预设文件并回填下拉框（不阻塞启动 / 切换媒体类型）"""
        presets: Optional[List[Dict]] = None
        try:
            presets = self._load_presets_from_disk()
        except Exception:  # noqa: BLE001 - 后台读失败不能拖垮 TUI
            logger.error('加载预设工作线程异常', exc_info=True)
        self._deliver(self._on_presets_loaded, presets)

    def _on_presets_loaded(self, presets: Optional[List[Dict]]) -> None:
        """预设加载完成（UI 线程）"""
        if self._shutting_down or not self._mounted or presets is None:
            return
        self._all_presets = list(presets)
        self._presets_loaded = True
        self._refresh_presets()

    def _selected_preset(self) -> Optional[Dict]:
        try:
            value = self.query_one('#preset-scheme', Select).value
        except NoMatches:
            return None
        try:
            index = int(str(value))
        except (TypeError, ValueError):
            return None
        if 0 <= index < len(self._preset_choices):
            return self._preset_choices[index]
        return None

    def _apply_selected_preset(self) -> None:
        record = self._selected_preset()
        if record is None:
            self._warn(t('请先选择一个预设', 'Select a preset first'))
            return
        self._apply_record(record)
        self.notify(t('已应用预设: {name}', 'Applied preset: {name}',
                      name=record.get('name', '')), title=t('预设', 'Presets'))

    def _save_current_preset(self) -> None:
        form = self._collect_form()
        if not form['format']:
            self._warn(t('请先选择输出格式', 'Choose an output format first'))
            return
        request = ConvertRequest(
            input_file=str(form['input_file']),
            media_type=str(form['media_type']),
            output_format=str(form['format']),
            options=dict(form['options']),
            output_dir=str(form['output_dir']),
        )
        opts = build_options(self.converter, request)

        def _saved(name: Optional[str]) -> None:
            if not name:
                return
            try:
                preset_store.save_preset(
                    name, str(form['media_type']), opts,
                    output_format=str(form['format']))
            except (OSError, ValueError) as exc:
                self.notify(t('保存预设失败: {error}', 'Failed to save preset: {error}',
                              error=exc), severity='error', title=t('预设', 'Presets'))
                return
            self._refresh_presets(reload=True)
            self.notify(t('已保存预设: {name}', 'Preset saved: {name}', name=name),
                        title=t('预设', 'Presets'))

        self.push_screen(
            TextPromptModal(
                t('保存参数预设', 'Save preset'),
                t('预设名称', 'Preset name'),
                placeholder=t('例如：B站 1080p', 'e.g. 1080p web'),
                value=f"{form['media_type']}-{form['format']}",
            ),
            _saved,
        )

    def _import_presets(self) -> None:
        default_path = str(app_paths.history_dir() / 'presets.json')
        self.push_screen(
            TextPromptModal(
                t('导入参数预设', 'Import presets'),
                t('JSON 文件路径', 'JSON file path'),
                placeholder=default_path,
                strip=False,
            ),
            self._import_presets_from_path,
        )

    def _import_presets_from_path(self, path: Optional[str]) -> None:
        """导入预设（UI 线程回调）：先校验源文件存在，再交给 core 合并"""
        if path is None:
            return
        raw = str(path)
        if not raw.strip():
            return
        source = Path(raw)
        if not source.is_file():
            self.notify(t('文件不存在: {path}', 'File not found: {path}', path=raw),
                        severity='error', title=t('预设', 'Presets'))
            return
        try:
            imported, skipped = preset_store.import_presets(source)
        except (OSError, ValueError) as exc:
            self.notify(t('导入失败: {error}', 'Import failed: {error}', error=exc),
                        severity='error', title=t('预设', 'Presets'))
            return
        self._refresh_presets(reload=True)
        self.notify(t('已导入 {count} 个预设（跳过 {skipped}）',
                      'Imported {count} presets ({skipped} skipped)',
                      count=imported, skipped=skipped),
                    title=t('预设', 'Presets'))

    def _export_presets(self) -> None:
        default_path = str(app_paths.history_dir() / 'presets.json')
        self.push_screen(
            TextPromptModal(
                t('导出参数预设', 'Export presets'),
                t('保存到 JSON 文件', 'Save to a JSON file'),
                placeholder=default_path,
                value=default_path,
                strip=False,
            ),
            self._export_presets_to_prompt,
        )

    def _export_presets_to_prompt(self, path: Optional[str]) -> None:
        """导出路径确认（UI 线程回调）：校验路径；目标已存在时先弹覆盖确认"""
        if path is None:
            return
        raw = str(path)
        if not raw.strip():
            self._warn(t('导出路径不能为空', 'Export path cannot be empty'))
            return
        validated = validate_output_path(raw)
        if validated is None:
            self._warn(t('导出路径无效: {path}', 'Invalid export path: {path}', path=raw))
            return
        target = Path(validated)
        if target.exists() and target.is_dir():
            self._warn(t('导出路径是一个目录: {path}',
                         'Export path is a directory: {path}', path=target))
            return
        if target.exists():
            def _confirmed(confirmed: Optional[bool]) -> None:
                if confirmed:
                    self._export_presets_to(target)

            self.push_screen(
                ConfirmModal(
                    t('覆盖预设文件', 'Overwrite preset file'),
                    t('文件已存在，是否覆盖？\n{path}',
                      'File already exists. Overwrite?\n{path}', path=target),
                    confirm_label=t('覆盖', 'Overwrite'),
                ),
                _confirmed,
            )
            return
        self._export_presets_to(target)

    def _export_presets_to(self, target: Path) -> None:
        """把预设导出到已确认的目标路径"""
        try:
            written = preset_store.export_presets(target)
        except (OSError, ValueError) as exc:
            self.notify(t('导出失败: {error}', 'Export failed: {error}', error=exc),
                        severity='error', title=t('预设', 'Presets'))
            return
        self.notify(t('已导出到: {path}', 'Exported to: {path}', path=written),
                    title=t('预设', 'Presets'))

    def _apply_record(self, record: Dict) -> None:
        """把历史 / 预设记录还原到左侧控件（不启动转换）。"""
        media_type = str(record.get('media_type') or '')
        if media_type not in MEDIA_TYPES:
            fmt = str(record.get('format') or '').lower()
            media_type = media_type_of(f'x.{fmt}') or 'video'
        # 历史 / 预设里的旧枚举值可能已不在当前选项里：
        # InvalidSelectValueError 不是 ValueError 子类，必须由 helper 预校验 + 捕获
        self._set_select_value('#media-type', media_type)
        self._apply_media_type(media_type)

        fmt = str(record.get('format') or '').lstrip('.').lower()
        if fmt:
            self._set_select_value('#format', fmt)

        options = record.get('options')
        if isinstance(options, dict):
            self._apply_options_dict(options)
        output_dir = str(record.get('output_dir') or '')
        if not output_dir and isinstance(options, dict):
            output_dir = str(options.get('output_dir') or '')
        if not output_dir:
            output = str(record.get('output') or '')
            output_dir = str(Path(output).parent) if output else ''
        if output_dir:
            self._set_input('#output-dir', output_dir)
        source = str(record.get('file') or '')
        if source:
            self._set_input('#input-file', source)

    def _apply_options_dict(self, options: Dict[str, object]) -> None:
        """把 ``ConvertOptions`` 字典映射到表单控件。"""
        def text(key: str) -> str:
            value = options.get(key)
            return '' if value is None else str(value)

        def set_select(selector: str, value: object) -> None:
            text_value = '' if value is None else str(value)
            self._set_select_value(selector, text_value)

        if self._media_type == 'video':
            width = options.get('width')
            height = options.get('height')
            if width or height:
                set_select('#resolution', 'custom')
                self._set_display('#size-row', True)
                self._set_input('#width', text('width'))
                self._set_input('#height', text('height'))
            else:
                set_select('#resolution', '')
                self._set_display('#size-row', False)
            self._set_input('#fps', text('fps'))
            self._set_input('#quality', text('quality'))
            self._set_input('#bitrate', text('bitrate'))
            set_select('#codec', options.get('codec'))
            set_select('#preset', options.get('preset'))
            set_select('#rate-control', options.get('rate_control'))
            self._set_input('#lookahead', text('lookahead'))
            self._set_switch('#use-gpu', bool(options.get('use_gpu')))
            self._set_input('#start-time', text('start_time'))
            self._set_input('#trim-duration', text('trim_duration'))
            set_select('#v-audio-codec', options.get('audio_codec'))
            set_select('#v-audio-bitrate', options.get('audio_bitrate'))
            self._set_switch('#stream-copy', bool(options.get('stream_copy')))
            self._set_switch('#remove-audio', bool(options.get('remove_audio')))
            set_select('#rotate', options.get('rotate'))
            self._set_switch('#flip-h', bool(options.get('flip_h')))
            self._set_switch('#flip-v', bool(options.get('flip_v')))
            for key, selector in (
                ('crop_w', '#crop-w'), ('crop_h', '#crop-h'),
                ('crop_x', '#crop-x'), ('crop_y', '#crop-y'),
            ):
                self._set_input(selector, text(key))
        elif self._media_type == 'image':
            self._set_input('#img-quality', text('quality'))
            self._set_input('#img-width', text('width'))
            self._set_input('#img-height', text('height'))
        else:
            set_select('#a-audio-codec', options.get('audio_codec'))
            set_select('#a-audio-bitrate', options.get('audio_bitrate'))

    def check_action(self, action: str, parameters: tuple) -> bool:
        """模态窗打开时禁用会绕过弹窗的全局动作；其余动作保持默认可用。"""
        if action in _MODAL_BLOCKED_ACTIONS and self._modal_open():
            return False
        return True

    def _modal_open(self) -> bool:
        return len(self.screen_stack) > 1

    def _reject_when_modal(self) -> bool:
        """有模态窗时拒绝启动新任务（避免叠窗 / 双任务共用 converter）。"""
        if self._modal_open():
            self._warn(t('请先关闭当前对话框再操作',
                         'Close the current dialog before doing that'))
            return True
        return False

    def action_about(self) -> None:
        """打开关于窗（F1）；已有模态窗时不叠加"""
        if self._modal_open():
            return
        self.push_screen(AboutModal(self._update_settings, self._build_info))

    def action_quit(self) -> None:
        """退出（忙碌 / 安装中先要求确认；3 秒内再按一次 q 强制退出，绝不锁死用户）"""
        if self._modal_open():
            # 弹窗打开时 q 不退出 App（Esc / 关闭按钮由弹窗自己处理）
            return
        if self._busy or self._installing_ffmpeg:
            now = time.monotonic()
            if self._force_quit_at and now - self._force_quit_at <= _FORCE_QUIT_WINDOW:
                self._force_quit_at = 0.0
                self._force_quit()
                return
            self._force_quit_at = now
            if self._busy:
                self._warn(t(
                    '转换进行中，请先按 x 取消再退出；3 秒内再按一次 q 可强制退出',
                    'Conversion in progress; press x to cancel, or press q again '
                    'within 3s to force quit'))
            else:
                self._warn(t('FFmpeg 正在安装，再按一次 q 可在 3 秒内强制退出',
                             'FFmpeg is being installed; press q again within 3s to force quit'))
            return
        self.exit()

    def _force_quit(self) -> None:
        """强制退出（UI 线程）：置位取消并终止子进程后立即退出界面。

        ``MediaConverter.cleanup()`` 现在只 terminate/kill、不 wait（Popen 由持有
        它的工作线程 finally 回收），因此这里可以直接在 UI 线程调用；winget
        安装通过 ``_install_cancel_event`` 让 core.ffmpeg_setup 终止 winget 进程树。
        强制退出用于「任务卡住 / 完成事件丢失导致 _busy 永久为 True」的兜底，
        不能再等取消 worker 返回。
        """
        self._shutting_down = True
        self._cancel_requested = True
        self._cancelling = True
        self._install_cancel_event.set()
        if self._mode == 'batch' and self._batch_queue is not None:
            try:
                self._batch_queue.cancel()
            except (OSError, RuntimeError):
                logger.warning('强制退出时取消批量队列失败', exc_info=True)
        try:
            self.converter.cleanup()
        except (OSError, RuntimeError):
            logger.warning('强制退出时清理转换器失败', exc_info=True)
        self.exit()

    # ---------------- 完成回调（UI 线程） ----------------

    def _on_convert_done(self, success: bool, request: ConvertRequest) -> None:
        """单文件转换结束"""
        # 先补发被节流掉的最后一条进度 / ETA，再落最终状态
        self._flush_pending_progress()
        self._busy = False
        self._mode = None
        self._cancelling = False
        self._force_quit_at = 0.0
        self._set_running(False)
        if success:
            self._progress_bar().update(progress=100)
            self._set_text('#phase', phase_label('done'))
            self._append_result(
                self._now(), Path(request.input_file).name,
                str(request.output_format).upper(),
                Path(request.output_file).name,
            )
            self.query_one('#tabs', TabbedContent).active = 'pane-result'
            self.notify(t('转换完成: {name}', 'Converted: {name}',
                          name=Path(request.output_file).name),
                        title=t('完成', 'Done'))
        elif self._cancel_requested:
            self._set_text('#phase', phase_label('cancelled'))
            self._append_result(self._now(), Path(request.input_file).name,
                                str(request.output_format).upper(),
                                _symbol('cancel') + t('已取消', 'Cancelled'))
        else:
            self._set_text('#phase', phase_label('failed'))
            self._append_result(self._now(), Path(request.input_file).name,
                                str(request.output_format).upper(),
                                _symbol('fail') + t('失败', 'Failed'))
            self.notify(t('转换失败，详见日志', 'Conversion failed, see the log'),
                        severity='error', title=t('失败', 'Failed'))
        self._cancel_requested = False

    def _on_task_done(self, task_id: int, input_file: str,
                      success: Optional[bool]) -> None:
        """批量任务单项完成（success 三态：True 完成 / False 失败 / None 取消）"""
        self._batch_done += 1
        if self._batch_total:
            self._progress_bar().update(total=self._batch_total, progress=self._batch_done)
            self._set_text('#phase', t(
                '批量转换中… {done}/{total}', 'Batch converting… {done}/{total}',
                done=self._batch_done, total=self._batch_total))
        if success is None:
            status = _symbol('cancel') + t('已取消', 'Cancelled')
        elif success:
            status = _symbol('ok') + t('完成', 'Done')
        else:
            status = _symbol('fail') + t('失败', 'Failed')
        self._append_result(
            self._now(), Path(input_file).name, '',
            status,
        )

    def _on_batch_all_done(self, success_count: int, total: int) -> None:
        """批量任务全部结束"""
        self._flush_pending_progress()
        cancelled = self._cancel_requested
        self._busy = False
        self._mode = None
        self._cancelling = False
        self._force_quit_at = 0.0
        self._batch_queue = None
        self._batch_paused = False
        self._set_running(False)
        if cancelled:
            phase = 'cancelled'
        else:
            phase = 'done' if success_count == total else 'failed'
        self._set_text('#phase', phase_label(phase))
        self._write_log(t(f'批量转换结束: {success_count}/{total} 成功',
                          f'Batch finished: {success_count}/{total} succeeded'))
        if cancelled:
            self.notify(t('批量转换已取消', 'Batch conversion cancelled'),
                        title=t('已取消', 'Cancelled'), severity='warning')
        else:
            self.notify(t('批量转换完成: {done}/{total}', 'Batch complete: {done}/{total}',
                          done=success_count, total=total),
                        title=t('完成', 'Done'),
                        severity='information' if success_count == total else 'warning')
        self._cancel_requested = False

    def _on_batch_done(self, success_count: int, total: int) -> None:
        """批量后台线程返回（兜底：未收到 all_done 事件时也复位界面）"""
        if self._busy:
            self._on_batch_all_done(success_count, total)

    def _on_probe_done(self, path: str, info: Dict) -> None:
        """文件信息读取完成"""
        if str(path) != self._input_path():
            self._restore_idle_phase()
            return
        if not info.get('valid'):
            reason = info.get('reason')
            message = {
                'missing': t('文件不存在', 'File not found'),
                'unsupported': t('不支持的媒体类型', 'Unsupported media type'),
                'not-ready': t('FFmpeg 尚未就绪，请稍候再试', 'FFmpeg is not ready yet, please retry'),
                'probe-failed': t('无法读取媒体信息', 'Cannot read media info'),
            }.get(str(reason), t('无法读取媒体信息', 'Cannot read media info'))
            self._set_text('#file-info', f'{_symbol("fail")}{message}')
            self._set_text('#phase', message)
            self.notify(message, severity='error', title=t('读取失败', 'Read failed'))
            return
        self._file_info = info
        self._set_text('#file-info', self._format_file_info(info))
        detected = media_type_of(path)
        if detected and detected != self._media_type:
            self._apply_media_type(detected)
        self._set_text('#phase', t('已读取: {name}', 'Loaded: {name}', name=Path(path).name))

    def _on_crop_detected(self, path: str, result: Optional[Dict]) -> None:
        """黑边检测完成：填充裁剪输入框（陈旧结果按输入路径丢弃）"""
        if str(path) != self._input_path():
            self._restore_idle_phase()
            return
        if not result:
            self._restore_idle_phase()
            self.notify(t('未检测到黑边或检测失败', 'No crop area detected (or detection failed)'),
                        severity='warning', title=t('检测', 'Detect'))
            return
        self._set_input('#crop-w', str(result.get('w', '')))
        self._set_input('#crop-h', str(result.get('h', '')))
        self._set_input('#crop-x', str(result.get('x', '')))
        self._set_input('#crop-y', str(result.get('y', '')))
        self._set_text('#phase', t('检测到裁剪区域: {w}×{h}+{x}+{y}',
                                   'Detected crop: {w}×{h}+{x}+{y}',
                                   w=result.get('w'), h=result.get('h'),
                                   x=result.get('x'), y=result.get('y')))

    def _restore_idle_phase(self) -> None:
        """陈旧探测 / 黑边结果被丢弃后，把「正在读取 / 检测」阶段文案复位为就绪"""
        if self._runtime_ready and not self._busy and not self._installing_ffmpeg:
            self._set_text('#phase', phase_label('idle'))

    # ---------------- 控件事件 ----------------

    def on_select_changed(self, event: Select.Changed) -> None:
        """下拉框变化：媒体类型切换 / 自定义分辨率显隐"""
        select_id = event.select.id
        if select_id == 'media-type':
            # _apply_media_type 内部已经刷新预设，这里不再重复读一次预设
            self._apply_media_type(str(event.value))
        elif select_id == 'resolution':
            custom = str(event.value) == 'custom'
            self._set_display('#size-row', custom)

    def on_input_submitted(self, event: Input.Submitted) -> None:
        """输入框回车：文件路径 → 读取信息；过滤框 → 重新渲染"""
        if event.input.id == 'input-file':
            self.action_probe()
        elif event.input.id == 'filter':
            self._cancel_filter_timer()
            self._render_results()

    def on_input_changed(self, event: Input.Changed) -> None:
        """过滤框实时过滤结果表（去抖：连续按键只在停顿后重绘一次）"""
        if event.input.id == 'filter':
            self._cancel_filter_timer()
            self._filter_timer = self.set_timer(
                _FILTER_DEBOUNCE_SECONDS, self._render_results)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        """按钮 → 对应动作"""
        if self._modal_open():
            # 弹窗按钮会冒泡到 App：不拦截会与 App 的按钮映射双触发
            return
        mapping = {
            'btn-convert': self.action_convert,
            'btn-cancel': self.action_cancel,
            'btn-batch': self.action_batch,
            'btn-preview': self.action_preview,
            'btn-crop': self.action_detect_crop,
            'btn-pause': self.action_toggle_pause,
            'btn-theme': self.action_toggle_theme,
            'btn-replay': self.action_replay_history,
            'btn-preset-apply': self._apply_selected_preset,
            'btn-preset-save': self._save_current_preset,
            'btn-preset-import': self._import_presets,
            'btn-preset-export': self._export_presets,
        }
        action = mapping.get(event.button.id or '')
        if action is not None:
            event.stop()
            action()

    # ---------------- 界面状态辅助 ----------------

    def _apply_media_type(self, media_type: str) -> None:
        """
        切换媒体类型：显隐参数组并重建输出格式选项

        Args:
            media_type: video / image / audio
        """
        media_type = media_type if media_type in MEDIA_TYPES else 'video'
        self._media_type = media_type
        self._set_display('#video-params', media_type == 'video')
        self._set_display('#image-params', media_type == 'image')
        self._set_display('#audio-params', media_type == 'audio')

        formats = FORMATS[media_type]
        try:
            fmt_select = self.query_one('#format', Select)
        except NoMatches:
            return
        previous = fmt_select.value if isinstance(fmt_select.value, str) else ''
        fmt_select.set_options([(fmt.upper(), fmt) for fmt in formats])
        preferred = previous if previous in formats else formats[0]
        try:
            fmt_select.value = preferred
        except (InvalidSelectValueError, ValueError, LookupError):
            try:
                fmt_select.value = formats[0]
            except (InvalidSelectValueError, ValueError, LookupError):
                logger.debug('无法设置输出格式下拉框')
        self._refresh_presets()

    def _set_running(self, running: bool) -> None:
        """
        切换运行态：转换相关按钮禁用/启用，取消按钮相反

        Args:
            running: 是否有任务在跑
        """
        for button_id in ('#btn-convert', '#btn-batch', '#btn-crop',
                          '#btn-preview'):
            try:
                self.query_one(button_id, Button).disabled = running
            except NoMatches:
                continue
        try:
            self.query_one('#btn-cancel', Button).disabled = not running
        except NoMatches:
            pass
        self._update_pause_button()

    def _ensure_idle(self) -> bool:
        """
        任务互斥检查

        Returns:
            bool: True 表示当前空闲，可以开始新任务
        """
        if self._installing_ffmpeg:
            self._warn(t('FFmpeg 正在安装中，请等待安装完成',
                         'FFmpeg is being installed; please wait'))
            return False
        if self._busy:
            self._warn(t('任务进行中，请等待完成或按 x 取消',
                         'A task is running; wait for it or press x to cancel'))
            return False
        return True

    def _build_request(self) -> Optional[ConvertRequest]:
        """
        从当前控件值构造转换请求（UI → 纯数据）

        Returns:
            Optional[ConvertRequest]: 校验失败时返回 None 并已提示用户
        """
        form = self._collect_form()
        path = str(form['input_file'])
        if not path:
            self._warn(t('请先填写输入文件路径', 'Please enter an input file path first'))
            return None
        if not Path(path).is_file():
            self._warn(t('文件不存在: {path}', 'File not found: {path}', path=path))
            return None
        if not form['format']:
            self._warn(t('请先选择输出格式', 'Please choose an output format first'))
            return None
        # 在构建请求前就用 core.validators 校验并回退：非法目录（.. / UNC /
        # 保留设备名）不进入请求与 opts.output_dir，保证「将使用源文件目录」的
        # 提示与实际输出位置一致（以前只提示不校验，converter 直接失败）。
        output_dir, invalid_dir = self._resolve_output_dir(form['output_dir'])
        if invalid_dir:
            self._warn(t('输出目录无效，将使用源文件目录',
                         'Invalid output directory; the source folder will be used'))
        return ConvertRequest(
            input_file=path,
            media_type=str(form['media_type']),
            output_format=str(form['format']),
            options=dict(form['options']),
            output_dir=output_dir,
            suffix='converted',
        )

    @staticmethod
    def _resolve_output_dir(raw: object) -> Tuple[str, bool]:
        """校验输出目录：返回 ``(规范化目录或空串, 是否填写了非法目录)``。

        空值表示「与源文件同目录」，合法；非法目录回退为空串（源目录）。
        """
        text = '' if raw is None else str(raw)
        if not text.strip():
            return '', False
        validated = validate_output_dir(text)
        if validated is None:
            return '', True
        return validated, False

    def _collect_form(self) -> Dict:
        """
        收集界面当前值（只在 UI 线程调用）

        Returns:
            Dict: media_type / format / input_file / output_dir / options
        """
        return {
            'media_type': self._media_type,
            'format': self._select_value('#format'),
            'input_file': self._input_path(),
            # 路径不 strip：合法目录名可能以空格开头 / 结尾
            'output_dir': self._text_value('#output-dir', strip=False),
            'options': self._collect_options(),
        }

    def _collect_options(self) -> Dict[str, object]:
        """
        收集参数区原始值（键名见 :func:`tui.worker.build_options`）

        Returns:
            Dict[str, object]: UI 原始值字典
        """
        if self._media_type == 'video':
            return {
                'resolution': self._select_value('#resolution'),
                'width': self._text_value('#width'),
                'height': self._text_value('#height'),
                'fps': self._text_value('#fps'),
                'quality': self._text_value('#quality'),
                'bitrate': self._text_value('#bitrate'),
                'codec': self._select_value('#codec'),
                'preset': self._select_value('#preset'),
                'rate_control': self._select_value('#rate-control'),
                'lookahead': self._text_value('#lookahead'),
                'use_gpu': self._switch_value('#use-gpu'),
                'start_time': self._text_value('#start-time'),
                'trim_duration': self._text_value('#trim-duration'),
                'audio_codec': self._select_value('#v-audio-codec'),
                'audio_bitrate': self._select_value('#v-audio-bitrate'),
                'stream_copy': self._switch_value('#stream-copy'),
                'remove_audio': self._switch_value('#remove-audio'),
                'rotate': self._select_value('#rotate'),
                'flip_h': self._switch_value('#flip-h'),
                'flip_v': self._switch_value('#flip-v'),
                'crop_w': self._text_value('#crop-w'),
                'crop_h': self._text_value('#crop-h'),
                'crop_x': self._text_value('#crop-x'),
                'crop_y': self._text_value('#crop-y'),
            }
        if self._media_type == 'image':
            return {
                'img_quality': self._text_value('#img-quality'),
                'img_width': self._text_value('#img-width'),
                'img_height': self._text_value('#img-height'),
            }
        return {
            'audio_codec': self._select_value('#a-audio-codec'),
            'audio_bitrate': self._select_value('#a-audio-bitrate'),
        }

    # ---------------- 结果表 ----------------

    def _load_history_rows(self) -> None:
        """同步读取历史并回填结果表（启动回填 / 测试 / 复位用）。"""
        records = history_rows(self.converter)
        rows, records = self._build_history_rows(records)
        self._apply_history_rows(rows, records)

    @staticmethod
    def _build_history_rows(
            records: List[Dict]) -> Tuple[List[Tuple[str, str, str, str]], List[Dict]]:
        """把历史记录转成结果表行与行→记录映射（纯函数，可在后台线程调用）"""
        rows: List[Tuple[str, str, str, str]] = []
        for record in records:
            file_path = str(record.get('file') or '')
            output = str(record.get('output') or '')
            rows.append((
                str(record.get('time') or ''),
                Path(file_path).name if file_path else '',
                str(record.get('format') or '').upper(),
                Path(output).name if output else '',
            ))
        return rows, list(records)

    def _apply_history_rows(self, rows: List[Tuple[str, str, str, str]],
                            records: List[Dict]) -> None:
        """把后台读好的历史行落到结果表（UI 线程）"""
        self._rows = list(rows)
        self._row_records = list(records)
        self._render_results()

    @work(thread=True, exit_on_error=False)
    def _history_job(self, notify_done: bool = False) -> None:
        """后台：读取历史记录并回填结果表（不阻塞启动 / 刷新）"""
        try:
            records = history_rows(self.converter)
            rows, records = self._build_history_rows(records)
        except Exception:  # noqa: BLE001 - 后台读失败不能拖垮 TUI
            logger.error('读取历史记录工作线程异常', exc_info=True)
            return
        self._deliver(self._on_history_loaded, rows, records, notify_done)

    def _on_history_loaded(self, rows: List[Tuple[str, str, str, str]],
                           records: List[Dict], notify_done: bool) -> None:
        """历史读取完成（UI 线程）"""
        if self._shutting_down or not self._mounted:
            return
        self._apply_history_rows(rows, records)
        if notify_done:
            self.notify(t('历史记录已刷新', 'History refreshed'),
                        title=t('结果', 'Results'))

    def _append_result(self, *cells: str) -> None:
        """插入一条实时结果（置顶）；无过滤词时增量插入，避免每行全表重绘。"""
        row = tuple(str(cell) for cell in cells)
        if len(row) != _RESULT_COLUMNS:
            return
        self._rows.insert(0, row)  # type: ignore[arg-type]
        self._row_records.insert(0, None)
        # 结果表上限：长会话 / 大批量只保留最近 _RESULT_ROW_LIMIT 行
        if len(self._rows) > _RESULT_ROW_LIMIT:
            del self._rows[_RESULT_ROW_LIMIT:]
            del self._row_records[_RESULT_ROW_LIMIT:]
            self._render_results()
            return
        try:
            filter_text = self.query_one('#filter', Input).value.strip()
            table = self.query_one('#results', DataTable)
        except NoMatches:
            return
        if filter_text:
            self._render_results()
            return
        # 当前 Textual 的 DataTable.add_row 不接受 index 参数：尝试置顶插入
        # 失败就回退全表重绘；行数已被上限约束，重绘成本有界。
        try:
            table.add_row(*row, index=0)
        except (TypeError, AttributeError):
            self._render_results()
            return
        self._visible_records.insert(0, None)

    def _render_results(self) -> None:
        """按过滤词重绘结果表，并记录每一行对应的历史记录。"""
        self._cancel_filter_timer()
        try:
            table = self.query_one('#results', DataTable)
            filter_text = self.query_one('#filter', Input).value.strip().lower()
        except NoMatches:
            return
        table.clear()
        self._visible_records = []
        for index, row in enumerate(self._rows):
            if filter_text and not any(filter_text in str(cell).lower() for cell in row):
                continue
            table.add_row(*row)
            record = self._row_records[index] if index < len(self._row_records) else None
            self._visible_records.append(record)

    def _cancel_filter_timer(self) -> None:
        """取消尚未触发的过滤去抖计时器"""
        timer = self._filter_timer
        self._filter_timer = None
        if timer is None:
            return
        try:
            timer.stop()
        except (AttributeError, RuntimeError):
            pass

    # ---------------- 小工具 ----------------

    def _input_path(self) -> str:
        """当前输入文件路径（不 strip：合法路径可能带首尾空格）"""
        return self._text_value('#input-file', strip=False)

    def _text_value(self, selector: str, *, strip: bool = True) -> str:
        """
        读取 Input 的值（不存在时返回空串）

        Args:
            selector: CSS 选择器
            strip: 是否去掉首尾空白；路径字段传 False，保留原样路径

        Returns:
            str: 控件值
        """
        try:
            value = self.query_one(selector, Input).value
        except NoMatches:
            return ''
        return value.strip() if strip else value

    def _select_value(self, selector: str) -> str:
        """
        读取 Select 的取值（空/未选择时返回空串）

        Args:
            selector: CSS 选择器

        Returns:
            str: 当前值
        """
        try:
            value = self.query_one(selector, Select).value
        except NoMatches:
            return ''
        return value if isinstance(value, str) else ''

    def _set_select_value(self, selector: str, value: object) -> bool:
        """
        安全设置 Select 值：不在选项内的旧值直接忽略（不抛未捕获异常）

        Textual 对未知值抛 ``InvalidSelectValueError``（不是 ``ValueError``
        子类）；历史 / 预设回放可能带来旧枚举，不能让它打崩界面。

        Args:
            selector: CSS 选择器
            value: 目标取值

        Returns:
            bool: True 表示已设置成功
        """
        text_value = '' if value is None else str(value)
        try:
            select = self.query_one(selector, Select)
        except NoMatches:
            return False
        try:
            select.value = text_value
        except (InvalidSelectValueError, ValueError, LookupError):
            logger.debug('Select %s 不接受历史值: %s', selector, text_value)
            return False
        return True

    def _switch_value(self, selector: str) -> bool:
        """
        读取 Switch 状态

        Args:
            selector: CSS 选择器

        Returns:
            bool: 是否打开
        """
        try:
            return bool(self.query_one(selector, Switch).value)
        except NoMatches:
            return False

    def _set_switch(self, selector: str, value: bool) -> None:
        """
        设置 Switch 状态（UI 线程；控件不存在时静默忽略）

        Args:
            selector: CSS 选择器
            value: 目标状态
        """
        try:
            self.query_one(selector, Switch).value = bool(value)
        except NoMatches:
            logger.debug('控件不存在: %s', selector)

    def _set_text(self, selector: str, text: str) -> None:
        """
        更新 Static 文案（UI 线程）

        Args:
            selector: CSS 选择器
            text: 新文案
        """
        try:
            self.query_one(selector, Static).update(text)
        except NoMatches:
            logger.debug('控件不存在: %s', selector)

    def _set_input(self, selector: str, value: str) -> None:
        """
        填充 Input 的值

        Args:
            selector: CSS 选择器
            value: 新值
        """
        try:
            self.query_one(selector, Input).value = value
        except NoMatches:
            logger.debug('控件不存在: %s', selector)

    def _set_display(self, selector: str, visible: bool) -> None:
        """
        显隐控件

        Args:
            selector: CSS 选择器
            visible: 是否显示
        """
        try:
            self.query_one(selector).display = visible
        except NoMatches:
            logger.debug('控件不存在: %s', selector)

    def _progress_bar(self) -> ProgressBar:
        """结果进度条"""
        return self.query_one('#progress', ProgressBar)

    def _write_log(self, line: str) -> None:
        """
        写入日志面板（必须在 UI 线程）

        Args:
            line: 日志文本
        """
        if not line:
            return
        try:
            self.query_one('#log', RichLog).write(line)
        except NoMatches:
            logger.debug('日志面板尚未挂载: %s', line)

    def _write_log_level(self, level: str, message: str) -> None:
        """
        按日志级别写入日志面板（带级别前缀，必须在 UI 线程）

        Args:
            level: info / warning / error
            message: 日志文本（已按当前语言本地化）
        """
        prefix = _level_prefix(level)
        self._write_log(f'{prefix}{message}')

    def _apply_log_message(self, level: str, message: str) -> None:
        """
        把一条来自业务层（含 core）的日志落到面板，并处理 GPU 中文文案

        - core 转换期的 GPU 回退警告（中文）→ 换成本地化成对文案；
        - core 的中文 GPU 结论 / 建议（初始化阶段已由 TUI 用成对文案说明过）
          → 丢弃，避免同一件事出现两段、英文界面出现成段中文；
        - 其余日志原样按级别写入。

        Args:
            level: info / warning / error
            message: 日志文本（可能由 core 直接给出中文）
        """
        pair = localize_core_gpu_log(message)
        if pair is not None:
            zh, en = pair
            self._write_log_level(level, t(zh, en))
            return
        if is_core_gpu_noise(message):
            return
        localized = localize_core_log(message)
        if localized is None:
            return
        self._write_log_level(level, localized)

    def _warn(self, message: str) -> None:
        """
        警告提示 + 日志

        Args:
            message: 文案
        """
        self._write_log(f'{_level_prefix("warning")}{message}')
        self.notify(message, severity='warning', title=t('提示', 'Notice'))

    def _format_file_info(self, info: Dict) -> str:
        """
        文件信息摘要（多行，供左栏显示）

        Args:
            info: probe_file 结果

        Returns:
            str: 摘要文本；无有效信息时返回空串
        """
        labels = {
            'codec': t('编码', 'Codec'),
            'resolution': t('分辨率', 'Resolution'),
            'fps': 'FPS',
            'duration': t('时长(s)', 'Duration(s)'),
            'size_mb': t('大小(MB)', 'Size(MB)'),
            'bitrate': t('码率(kbps)', 'Bitrate(kbps)'),
        }
        lines = [
            f'{labels.get(key, key)}: {value}'
            for key, value in summary_lines(info)
        ]
        return '\n'.join(lines)

    @staticmethod
    def _now() -> str:
        """当前时间字符串（结果表用）"""
        from datetime import datetime
        return datetime.now().strftime('%H:%M:%S')
