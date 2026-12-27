import os
import math
import re
import time
import uuid
import subprocess
import logging
import threading
from collections import deque
from dataclasses import replace as dataclass_replace
from pathlib import Path
from queue import Queue, Empty
from typing import Any, Optional, List, Callable, Dict

from .options import ConvertOptions
from .ffmpeg import FFmpegManager, GPU_REASON_LABELS, vaapi_devices
from .history import HistoryManager
from .paths import history_dir
from .validators import (
    validate_extra_args, validate_output_dir, validate_output_path,
)
from .constants import (
    VIDEO_EXTS, IMAGE_EXTS, AUDIO_EXTS, ALL_MEDIA_EXTS,
    FFMPEG_SUBPROCESS_TIMEOUT,
)
from .probe import MediaProbe
from .command_builder import CommandBuilder
from .progress_parser import ProgressParser
from . import platform_compat as pc

logger = logging.getLogger('MediaConverter')

#: 绝对运行时间上限（秒）：初始等待与进度续期都不能突破它，
#: 防止「只要还有进度行就无限续期」让挂死/异常任务永久占用队列槽位。
_MAX_TOTAL_TIMEOUT = 12 * 3600.0
#: 未知时长时的初始等待窗口（秒）；已知时长按 ``duration*10+120`` 线性放宽，
#: 实际运行时间统一由 ``_MAX_TOTAL_TIMEOUT`` 绝对上限兜底（见 ``_run_ffmpeg``）
_MAX_INITIAL_TIMEOUT = 3600
#: 单个输出行进入 UI / 日志前的最大长度（超长行截断，避免拖垮日志与正则）
_MAX_LOG_LINE_CHARS = 2000
#: 有界收集的错误行条数（损坏输入逐帧报错时内存不能线性增长）
_MAX_ERROR_LINES = 80
#: FFmpeg 空输出时的固定提示（rc==0 但没编码任何帧，只写了容器头）
_EMPTY_OUTPUT_MARKERS = ('Output file is empty', 'nothing was encoded')
#: 允许的输出扩展名（白名单；未知后缀直接拒绝，不生成无意义命令）
_ALLOWED_OUTPUT_EXTS = frozenset(ALL_MEDIA_EXTS | {'.gif'})
#: 流复制（-c copy）的目标容器白名单：gif 等无法承载常见视频编码的容器直接拒绝；
#: webm / flv 能力有限，再用下方的编码兼容表按源编码判断。
_STREAM_COPY_SAFE_EXTS = frozenset({
    '.mp4', '.mkv', '.mov', '.avi', '.ts', '.m2ts', '.m4v', '.wmv',
    '.webm', '.flv',
})
#: 流复制时目标容器能承载的源编码（ffprobe ``codec_name`` 小写）。
#: 只列能力受限的容器；源编码未知（无探测缓存）时保守放行，由 FFmpeg 最终判定。
_STREAM_COPY_CONTAINER_CODECS = {
    '.webm': (
        frozenset({'vp8', 'vp9', 'av1'}),
        frozenset({'', 'opus', 'vorbis'}),
    ),
    '.flv': (
        frozenset({'h264', 'flv1', 'vp6f', 'vp6a'}),
        frozenset({'', 'aac', 'mp3'}),
    ),
}

_ANSI_ESCAPE_RE = re.compile(
    r'\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07]*(?:\x07|\x1b\\)')
_CONTROL_CHARS_RE = re.compile(r'[\x00-\x08\x0b-\x1f\x7f-\x9f]')


def _sanitize_log_text(text: object, max_chars: int = _MAX_LOG_LINE_CHARS) -> str:
    """清洗进入 UI 面板 / 日志文件的文本。

    去掉 ANSI 转义与 C0/C1 控制字符、把 CR/LF 折成空格，防止媒体文件内容
    或文件名向日志 / 进度面板注入控制序列或伪造换行（日志行注入）。
    超长文本按 ``max_chars`` 截断（``<=0`` 表示不截断）。
    """
    if text is None:
        return ''
    cleaned = str(text)
    cleaned = _ANSI_ESCAPE_RE.sub('', cleaned)
    cleaned = cleaned.replace('\r', ' ').replace('\n', ' ').replace('\t', ' ')
    cleaned = _CONTROL_CHARS_RE.sub('', cleaned)
    if max_chars > 0 and len(cleaned) > max_chars:
        cleaned = cleaned[:max_chars] + '…(已截断)'
    return cleaned

_FFMPEG_ERROR_RE = re.compile(
    r'\b(error|invalid|failed|unable|no such|not found|permission denied|'
    r'cannot|denied|aborted|doesn.t exist)\b', re.IGNORECASE)

# 诊断用：FFmpeg 错误输出 → 中文可读原因
_FAILURE_HINTS = (
    (re.compile(r'no space left|disk full|not enough space', re.IGNORECASE),
     '磁盘空间不足'),
    (re.compile(r'permission denied|access is denied', re.IGNORECASE),
     '权限不足或文件正被其它程序占用'),
    (re.compile(r'invalid data found|could not find codec parameters|moov atom not found',
                re.IGNORECASE),
     '输入文件损坏或格式不受支持'),
    (re.compile(r'unknown encoder|encoder .* not found|unknown codec', re.IGNORECASE),
     'FFmpeg 不支持所选编码器'),
    (re.compile(r'driver does not support|minimum required nvidia driver', re.IGNORECASE),
     '显卡驱动版本过旧，硬件编码不可用（请更新驱动或关闭 GPU 加速）'),
    (re.compile(r'cannot load nvcuda|amfrt64.*failed|error creating a mfx session',
                re.IGNORECASE),
     '显卡驱动或硬件编码运行库异常（请更新驱动或关闭 GPU 加速）'),
    (re.compile(r'cannot load libva|libva error|failed to initialise vaapi|'
                r'no va display|vaapi.*not available|impossible to convert', re.IGNORECASE),
     'VAAPI 硬件编码不可用（请检查显卡驱动 / libva，或关闭 GPU 加速）'),
    (re.compile(r'videotoolbox.*(?:not|fail|error)|vtcompressionsession|'
                r'no videotoolbox|hardware accelerator failed', re.IGNORECASE),
     'VideoToolbox 硬件编码不可用（请关闭 GPU 加速后重试）'),
    # 必须排在 "error while opening encoder" 之前：奇数宽高会让 x264 先报
    # "not divisible by 2" 再报 encoder 初始化失败，后者会把用户引向错误方向。
    (re.compile(r'not divisible by 2', re.IGNORECASE),
     '分辨率或裁剪尺寸必须是偶数（x264/x265 的 4:2:0 限制），请调整宽高后重试'),
    (re.compile(r'error while opening encoder|initializeencoder failed', re.IGNORECASE),
     '编码器初始化失败（编码参数与硬件不匹配）'),
    (re.compile(r'error (?:while )?opening output|error initializing output|'
                r'error writing trailer', re.IGNORECASE),
     '输出文件无法写入（请检查路径、权限与磁盘空间）'),
    (re.compile(r'matches no streams', re.IGNORECASE),
     '源文件缺少所选轨道（例如没有音频流）'),
    (re.compile(r'conversion failed', re.IGNORECASE),
     'FFmpeg 转换未完成（详见下方 FFmpeg 输出）'),
    (re.compile(r'option not found|unrecognized option', re.IGNORECASE),
     '当前 FFmpeg 版本不支持该参数（可能是编码器或封装格式不匹配）'),
    (re.compile(r'filter not found|error initializing filter', re.IGNORECASE),
     '当前 FFmpeg 缺少所选滤镜（请更新 FFmpeg 或关闭相关参数）'),
    (re.compile(r'invalid stream specifier|matches no streams', re.IGNORECASE),
     '源文件缺少所选轨道或轨道序号无效'),
)

# 失败时写进日志文件的输出行数（保留上下文，日志要"看得懂"）
_FAILURE_TAIL_LINES = 20

# 硬件编码器名（GPU 路径失败后回退 CPU 时需要清除用户显式选择的硬件编码器）
# Windows: NVENC / AMF / QSV；macOS: VideoToolbox；Linux: VAAPI（+ QSV/NVENC）
_GPU_CODEC_NAMES = frozenset({
    'h264_nvenc', 'hevc_nvenc', 'av1_nvenc',
    'h264_amf', 'hevc_amf', 'av1_amf',
    'h264_qsv', 'hevc_qsv', 'av1_qsv',
    'h264_videotoolbox', 'hevc_videotoolbox', 'prores_videotoolbox',
    'h264_vaapi', 'hevc_vaapi', 'av1_vaapi', 'mjpeg_vaapi', 'vp8_vaapi', 'vp9_vaapi',
})

# 这些失败与硬件加速无关，CPU 重试也不会成功（避免白白多转一遍）
_NO_GPU_RETRY_RE = re.compile(
    r'no space left|disk full|permission denied|access is denied|'
    r'invalid data found|could not find codec parameters|moov atom not found|'
    r'no such file|could not open input|could not open file|'
    r'not divisible by 2|option not found|unrecognized option|'
    r'filter not found|invalid stream specifier|matches no streams|'
    r'error initializing filter',
    re.IGNORECASE,
)


#: 初始超时下限（秒）。滤镜图初始化阶段 FFmpeg 还没有进度输出，短任务也不能
#: 只靠「时长×10+120」给得太紧；收到第一条进度行后仍按 180s 心跳续期。
_MIN_INITIAL_TIMEOUT = 600


def _initial_timeout(total_duration: float) -> int:
    """计算首次 deadline 的等待秒数（收到进度行后由 180s 心跳接管）

    ``total_duration`` 来自容器时长（秒）；探测不到时沿用 3600s 上限。
    这里只放宽、不收紧：慢而健康的转码由心跳续期保护，初始值偏大不会
    让挂死进程无限存活（无进度输出 180s 后一样会被终止）。初始窗口与
    续期在 ``_run_ffmpeg`` 里都受 ``_MAX_TOTAL_TIMEOUT`` 绝对上限约束
    （初始值本身保持线性，避免把 2 小时以上的慢转码首窗误压到 1 小时）。
    """
    if (not isinstance(total_duration, (int, float))
            or not math.isfinite(total_duration) or total_duration <= 0):
        return int(_MAX_INITIAL_TIMEOUT)
    return int(max(_MIN_INITIAL_TIMEOUT, total_duration * 10 + 120))


def _command_uses_gpu(cmd: List[str]) -> bool:
    """命令是否真的用到了硬件加速（按参数 token 精确匹配）

    旧实现对整条命令做 ``' '.join(...).lower()`` 子串匹配：ffmpeg 路径里
    若恰好含 ``-hwaccel`` / ``nvenc`` 等字样，纯软件命令会被误判成「用过
    GPU」，从而白跑一遍全量 CPU 重试。这里只认独立 token。
    """
    for part in cmd:
        token = str(part)
        if token in ('-hwaccel', '-vaapi_device'):
            return True
        if token.lower() in _GPU_CODEC_NAMES:
            return True
    return False


def _format_cmd(cmd: List[str]) -> str:
    """把命令列表整理成可直接复制的命令行（失败诊断用，按平台引号规则）"""
    try:
        return pc.shell_join([str(part) for part in cmd])
    except (TypeError, ValueError):
        return ' '.join(str(part) for part in cmd)


def _same_file(left: str, right: str) -> bool:
    """判断两个路径是否指向同一个文件（跨平台、大小写 / 符号链接 / 硬链接安全）

    两个路径都存在时优先用 ``os.path.samefile``（按文件 ID 判定，能识别
    硬链接别名）；任一不存在时退回 realpath + normcase 比较。
    """
    try:
        if os.path.exists(left) and os.path.exists(right):
            if os.path.samefile(left, right):
                return True
    except (OSError, ValueError):
        pass

    def _normalized(path: str) -> str:
        try:
            return os.path.normcase(os.path.realpath(os.path.abspath(path)))
        except (OSError, ValueError):
            return os.path.normcase(os.path.abspath(path))

    return _normalized(left) == _normalized(right)


class MediaConverter:

    #: 供 ConversionQueue 等调用方识别「支持按 owner 取消作用域」的能力标记。
    #: 用类属性而不是方法探测，避免 MagicMock / 测试替身被误判为具备该能力。
    supports_scoped_cancel = True

    def __init__(self, on_log: Optional[Callable] = None, on_progress: Optional[Callable] = None):
        self._on_log = on_log or (lambda lvl, msg: None)
        self._on_progress = on_progress or (lambda msg: None)
        self._on_progress_pct: Callable = lambda pct: None
        self._on_eta: Callable = lambda eta: None
        self._ffmpeg_mgr = FFmpegManager()
        self.history = HistoryManager()
        self._active_processes: set = set()
        # 子进程 → 取消作用域（owner）；None/缺省登记的子进程只受全局 cleanup() 管理
        self._process_owners: Dict[object, object] = {}
        self._process_lock = threading.Lock()
        self._callback_lock = threading.Lock()
        self._callbacks_owner = None
        self._cancel_event = threading.Event()
        self._cancel_gen = 0
        #: 已被按作用域取消的 owner（只拒绝该 owner 的任务，不影响其它任务）
        self._cancelled_owners: set = set()
        self._gpu_warned = False
        self._gpu_warn_lock = threading.Lock()
        #: 在途输出路径（规范化后）：两个任务同时写同一输出时拒绝后启动的那个
        self._inflight_outputs: set = set()
        self._inflight_lock = threading.Lock()
        self._probe = MediaProbe(
            self._ffmpeg_mgr,
            process_start=self._register_process,
            process_end=self._unregister_process)
        self._cmd_builder = CommandBuilder(self._ffmpeg_mgr)
        self._progress = ProgressParser()

    def _register_process(self, process, owner=None) -> None:
        """登记由探测/缩略图/裁剪切起的子进程（供 cleanup 统一终止）"""
        with self._process_lock:
            self._active_processes.add(process)
            if owner is None:
                self._process_owners.pop(process, None)
            else:
                self._process_owners[process] = owner

    def _unregister_process(self, process) -> None:
        with self._process_lock:
            self._active_processes.discard(process)
            self._process_owners.pop(process, None)

    # 公开别名：剪辑页的雪碧图 / 关键帧子进程也要纳入统一生命周期管理
    def register_process(self, process, owner=None) -> None:
        """登记一个子进程，``cleanup()`` 时统一终止（公开接口）"""
        self._register_process(process, owner=owner)

    def unregister_process(self, process) -> None:
        """子进程自然结束后注销登记（公开接口）"""
        self._unregister_process(process)

    # ── 回调读取 / 隔离 ──

    def _snapshot_callbacks(self):
        """在锁内快照四个回调，避免读取与 set/reset_callbacks 竞态"""
        with self._callback_lock:
            return (self._on_log, self._on_progress,
                    self._on_progress_pct, self._on_eta)

    @staticmethod
    def _invoke_callback(callback, label: str, *args) -> None:
        """调用 UI 回调并隔离异常：回调抛错不能打断转换 / 队列线程"""
        try:
            callback(*args)
        except Exception as exc:  # noqa: BLE001 - 回调来自 UI 层，任何异常都不能打断业务
            logger.warning("UI 回调执行异常 (%s): %s", label, exc, exc_info=True)

    def _emit_log(self, level: str, message: str) -> None:
        """线程安全地转发日志（读取快照 + 清洗控制字符 + 异常隔离）"""
        with self._callback_lock:
            callback = self._on_log
        self._invoke_callback(callback, 'on_log', level,
                              _sanitize_log_text(message, 4000))

    def _emit_progress(self, line: str) -> None:
        with self._callback_lock:
            callback = self._on_progress
        self._invoke_callback(callback, 'on_progress',
                              _sanitize_log_text(line, _MAX_LOG_LINE_CHARS))

    def _emit_progress_pct(self, pct: int) -> None:
        with self._callback_lock:
            callback = self._on_progress_pct
        self._invoke_callback(callback, 'on_progress_pct', pct)

    def _emit_eta(self, eta: str) -> None:
        with self._callback_lock:
            callback = self._on_eta
        self._invoke_callback(callback, 'on_eta', eta)

    def set_callbacks(self, on_log=None, on_progress=None, on_progress_pct=None,
                      on_eta=None, owner=None):
        """桥接回调；``owner`` 标记当前持有者（worker），供代际防护"""
        with self._callback_lock:
            if on_log is not None:
                self._on_log = on_log
            if on_progress is not None:
                self._on_progress = on_progress
            if on_progress_pct is not None:
                self._on_progress_pct = on_progress_pct
            if on_eta is not None:
                self._on_eta = on_eta
            if owner is not None:
                self._callbacks_owner = owner

    def reset_callbacks(self, owner=None):
        """清除回调引用（worker 完成/失败后调用），防止悬空闭包指向已删除的 QThread。

        传入 ``owner`` 时只允许当前持有者清除：取消超时后旧线程仍在运行，
        其 finally 里的 reset 不能清掉新 worker 刚桥接的回调（共享 converter）。
        """
        with self._callback_lock:
            if (owner is not None and self._callbacks_owner is not None
                    and owner is not self._callbacks_owner):
                return
            self._callbacks_owner = None
            self._on_log = lambda lvl, msg: None
            self._on_progress = lambda msg: None
            self._on_progress_pct = lambda pct: None
            self._on_eta = lambda eta: None

    @property
    def ffmpeg_path(self) -> Optional[str]:
        return self._ffmpeg_mgr.ffmpeg_path

    @property
    def ffprobe_path(self) -> Optional[str]:
        return self._ffmpeg_mgr.ffprobe_path

    @property
    def gpu_type(self) -> Optional[str]:
        return self._ffmpeg_mgr.gpu_type

    @property
    def hwaccel(self) -> Optional[str]:
        return self._ffmpeg_mgr.hwaccel

    @property
    def gpu_name(self) -> str:
        return self._ffmpeg_mgr.gpu_name

    @property
    def gpu_status(self):
        """显卡硬件与硬件编码能力检测结论（core.ffmpeg.GPUStatus）"""
        return self._ffmpeg_mgr.gpu_status

    def _qsv_output_format(self, opts: ConvertOptions, output_ext: str) -> str:
        """QSV 硬件解码的输出像素格式（避免 CPU 滤镜接不住 qsv 帧）

        FFmpeg 对 ``-hwaccel qsv`` 的旧兼容默认值是把解码帧留在 qsv 显存格式，
        一旦滤镜链里有任何 CPU 滤镜（crop / scale / fps / 降噪 / 补帧…）就会报
        "Impossible to convert between the formats"。这里在需要 CPU 处理或输出
        编码器不是 QSV 时显式下载为 ``nv12``；无滤镜且仍是 QSV 编码时保留
        ``qsv`` 零拷贝路径（同时避免未来 FFmpeg 改默认值带来的行为漂移）。
        """
        try:
            has_filters = bool(self._cmd_builder.build_filter(opts))
        except (AttributeError, TypeError, ValueError):
            has_filters = True
        if has_filters:
            return 'nv12'
        codec = opts.codec
        if not codec:
            try:
                codec = self._cmd_builder.get_gpu_encoder(output_ext)
            except (AttributeError, TypeError, ValueError):
                codec = None
        return 'qsv' if str(codec or '').lower().endswith('_qsv') else 'nv12'

    def _vaapi_device(self) -> Optional[str]:
        """
        VAAPI 渲染节点（仅当硬件解码走 VAAPI 时返回到可用节点）

        VAAPI 编码必须在 ``-i`` 之前注入 ``-vaapi_device <render node>``，
        否则 FFmpeg 会报 "Cannot open VAAPI device"。

        Returns:
            Optional[str]: 设备路径；非 VAAPI 路径或无可用节点返回 None
        """
        if self.hwaccel != 'vaapi':
            return None
        try:
            devices = vaapi_devices()
        except (OSError, ValueError):
            return None
        return devices[0] if devices else None

    @property
    def gpu_hint(self) -> str:
        """一行中文的 GPU 加速结论（供状态栏 / TUI 展示）"""
        status = self.gpu_status
        if status.usable:
            return f'GPU 加速: {status.display_name or self.gpu_name}'
        if status.hardware_detected:
            label = GPU_REASON_LABELS.get(status.reason, status.reason)
            return (f'检测到 {status.display_name}，但硬件编码不可用'
                    f'（{label}），已改用 CPU')
        return '未检测到可用的显卡硬件编码，使用 CPU 编码'

    def init(self) -> bool:
        path = self._ffmpeg_mgr.find_ffmpeg()
        if not path:
            self._emit_log('error',
                           f'未找到 FFmpeg，请将 {pc.FFMPEG_EXE} 放在程序目录，'
                           f'或用包管理器安装后设置 FFMPEG_PATH')
            return False
        ver = self._ffmpeg_mgr.get_version()
        self._emit_log('info', f'FFmpeg: {ver}')
        # 指纹与首次记录不一致时不能只在文件日志里 warning：UI 日志面板必须可见
        hash_warning = getattr(self._ffmpeg_mgr, 'ffmpeg_hash_warning', '')
        if hash_warning:
            for warning_line in str(hash_warning).splitlines():
                if warning_line.strip():
                    self._emit_log('warning', warning_line)
        self._ffmpeg_mgr.detect_gpu()
        status = self.gpu_status
        with self._gpu_warn_lock:
            self._gpu_warned = False
        # 写进日志文件的一行环境摘要（排障时不用猜硬件状态）
        logger.info(
            "GPU 状态: reason=%s usable=%s hardware=%s driver=%s required=%s encoder=%s",
            status.reason, status.usable,
            status.hardware_name or status.hardware_type or '-',
            status.driver_version or '-', status.required_version or '-',
            status.encoder or '-',
        )
        if status.usable:
            self._emit_log('info', f'GPU 加速: {self.gpu_name}')
            if status.hardware_name:
                driver = f'，驱动 {status.driver_version}' if status.driver_version else ''
                self._emit_log('info', f'显卡: {status.hardware_name}{driver}')
        elif status.hardware_detected:
            # 识别到显卡但不可用：必须让用户看到原因与修复方法，
            # 不能只记 DEBUG 后静默回退（旧行为会让用户以为"没识别到显卡"）。
            self._emit_log('warning', status.message or self.gpu_hint)
            for advice_line in (status.advice or '').splitlines():
                if advice_line.strip():
                    self._emit_log('warning', advice_line)
            self._emit_log('info', '已自动使用 CPU 软件编码，转换仍可正常完成')
        else:
            self._emit_log('info', '未检测到可用的显卡硬件编码，使用 CPU 软件编码')
        return True

    @staticmethod
    def _terminate_processes(processes) -> None:
        """非阻塞地终止一批子进程（terminate 兜底 kill；不 wait，回收交给持有线程）"""
        for proc in processes:
            try:
                if proc.poll() is None:
                    proc.terminate()
            except (OSError, ValueError):
                pass
            try:
                if proc.poll() is None:
                    proc.kill()
            except (OSError, ValueError):
                pass

    def cleanup(self):
        """终止全部活跃子进程（全局取消）。

        只 terminate/kill、**不 wait**：对同一个 ``Popen`` 的回收交给持有它的
        线程（``_run_ffmpeg`` / ``_run_capture`` / split_segments 的 finally
        会 wait 收尸），避免 GUI / TUI 线程与工作线程同时 wait 同一个 Popen。
        """
        self._cancel_event.set()
        with self._process_lock:
            self._cancel_gen += 1
            procs = list(self._active_processes)
            self._active_processes.clear()
            self._process_owners.clear()
        self._terminate_processes(procs)

    def cancel_owner(self, owner) -> None:
        """按 owner（任务 / 批次作用域）取消：只终止该 owner 的子进程。

        与 ``cleanup()`` 的区别：不置位全局取消标志、不递增全局取消代际，
        因此不会影响同一 converter 上其它 owner 正在跑的转换 / 探测子进程。
        后续携带同一 ``owner`` 的 ``convert()`` / ``run_command()`` 会立即拒绝，
        直到调用方 ``release_owner(owner)`` 释放。
        """
        if owner is None:
            self.cleanup()
            return
        with self._process_lock:
            self._cancelled_owners.add(owner)
            procs = [proc for proc, proc_owner in self._process_owners.items()
                     if proc_owner is owner]
        self._terminate_processes(procs)

    def release_owner(self, owner) -> None:
        """批次结束：释放 owner 的取消状态与残留进程映射（由队列在 finally 调用）"""
        if owner is None:
            return
        with self._process_lock:
            self._cancelled_owners.discard(owner)
            stale = [proc for proc, proc_owner in self._process_owners.items()
                     if proc_owner is owner]
            for proc in stale:
                self._process_owners.pop(proc, None)

    def _cancellation_requested(self, gen: Optional[int] = None,
                                owner=None) -> bool:
        """当前任务是否应取消（全局取消 / 代际变化 / 所属 owner 被取消）"""
        with self._process_lock:
            if self._cancel_event.is_set():
                return True
            if gen is not None and gen != self._cancel_gen:
                return True
            return owner is not None and owner in self._cancelled_owners

    def _reserve_output(self, output_file: str) -> bool:
        """登记在途输出路径；已被其它任务占用时返回 False（防并发写同一文件）"""
        key = os.path.normcase(os.path.abspath(output_file))
        with self._inflight_lock:
            if key in self._inflight_outputs:
                return False
            self._inflight_outputs.add(key)
            return True

    def _release_output(self, output_file: str) -> None:
        key = os.path.normcase(os.path.abspath(output_file))
        with self._inflight_lock:
            self._inflight_outputs.discard(key)

    def _warn_gpu_unusable_once(self) -> None:
        """用户勾选 GPU 但硬件不可用时提示一次（多线程并发下只提示一次）"""
        with self._gpu_warn_lock:
            if self._gpu_warned:
                return
            self._gpu_warned = True
        status = self.gpu_status
        self._emit_log('warning',
                       f'GPU 加速不可用，本次将使用 CPU 编码：{self.gpu_hint}')
        for advice_line in (status.advice or '').splitlines():
            if advice_line.strip():
                self._emit_log('warning', advice_line)

    def reset_cancellation(self):
        """用户显式开始新任务前的授权调用：解除上次取消状态并递增代际。

        取消是单向的 —— `cleanup()`/`cancel()` 之后，任何在途或排队中的
        `convert()` 等任务调用都会被拒绝（代际不匹配），
        只有调用本方法后才能启动新任务，从而消除"取消后任务仍偷偷启动"的竞态。
        """
        with self._process_lock:
            self._cancel_gen += 1
            self._cancel_event.clear()

    # ── 探测委托 ──

    def get_info(self, filepath: str) -> dict:
        return self._probe.get_info(filepath)

    def get_duration(self, filepath: str) -> float:
        return self._probe.get_duration(filepath)

    def get_file_summary(self, filepath: str) -> Dict:
        return self._probe.get_file_summary(filepath)

    def get_keyframes(self, filepath: str) -> List[float]:
        """关键帧时间戳列表（剪辑时间轴吸附 / 流复制校验；失败返回空列表）"""
        return self._probe.get_keyframes(filepath)

    def cancel_probes(self) -> None:
        """终止探测子进程（雪碧图 / 关键帧 worker 取消时联动收尸）"""
        self._probe.cancel_active()

    def get_streams(self, filepath: str) -> List[Dict]:
        """音轨 / 字幕轨列表（多轨选择；失败返回空列表）"""
        return self._probe.get_streams(filepath)

    def get_cached_info(self, filepath: str) -> dict:
        """只读探测缓存（不触发 ffprobe）；未命中返回空字典"""
        return self._probe.get_cached_info(filepath)

    def has_filter(self, name: str) -> bool:
        """当前 FFmpeg 是否包含指定滤镜（可选滤镜可用性判断用）"""
        checker = getattr(self._ffmpeg_mgr, 'has_filter', None)
        if not callable(checker):
            return False
        try:
            return bool(checker(name))
        except (OSError, ValueError, TypeError, RuntimeError):
            return False

    @property
    def command_builder(self) -> CommandBuilder:
        """命令构建器（剪辑页的高级导出命令复用其编码器/质量参数）"""
        return self._cmd_builder

    @staticmethod
    def _output_ext_allowed(output_file: str) -> bool:
        return Path(output_file).suffix.lower() in _ALLOWED_OUTPUT_EXTS

    def _validate_output_target(self, output_file: str, opts: ConvertOptions):
        """校验输出路径并返回 ``(规范化绝对路径, 允许根, 错误信息)``

        ``opts.output_dir`` 一旦给出，``validate_output_dir()`` 的返回值（规范化
        后的允许根）必须真正用于约束输出路径，而不能校验完就丢弃。
        """
        allowed_root = None
        if opts.output_dir:
            validated_root = validate_output_dir(opts.output_dir)
            if validated_root is None:
                return None, None, f'无效输出目录: {opts.output_dir}'
            allowed_root = validated_root
        validated_output = validate_output_path(
            output_file, allowed_root=allowed_root)
        if validated_output is None:
            if allowed_root is not None:
                return None, allowed_root, (
                    f'输出路径不在允许的输出目录内或文件名非法: {output_file}')
            return None, None, f'输出路径非法: {output_file}'
        if not self._output_ext_allowed(validated_output):
            return None, allowed_root, f'不支持的输出格式: {output_file}'
        return validated_output, allowed_root, ''

    def _resolve_io_paths(self, input_file: str, output_file: str,
                          opts: ConvertOptions):
        """规范化输入 / 输出路径并校验输出目标；返回 ``(输入, 输出, 错误)``"""
        output_abs, _root, error = self._validate_output_target(output_file, opts)
        if error:
            return None, None, error
        input_abs = os.path.abspath(input_file) if input_file else ''
        return input_abs, output_abs, ''

    def run_command(self, cmd: List[str], input_file: str, output_file: str,
                    opts: Optional[ConvertOptions] = None,
                    add_to_history: bool = False,
                    progress_duration: Optional[float] = None,
                    owner=None,
                    segments_out: Optional[List[str]] = None) -> bool:
        """执行一条由调用方构建的 FFmpeg 命令（剪辑页高级导出用）

        复用 ``_run_ffmpeg`` 的进度 / 取消 / 超时 / 失败诊断 / 半成品清理，
        但不写历史记录（``ConvertOptions`` 无法完整表达高级处理参数，写历史
        会导致「回放」结果与导出不一致）。

        Args:
            cmd: 完整命令列表（首项为 ffmpeg）
            input_file: 源文件（用于进度基准与时长）
            output_file: 输出文件
            opts: 进度 / 历史相关的基础选项（可为空）
            add_to_history: 是否写历史（默认 False）
            progress_duration: 真实输出时长（秒）；高级 / 多段导出的输出是
                选区 span 或多段总时长，用它做进度基准，避免按源全时长估算
            owner: 可选取消作用域（批量队列按 owner 取消时使用）
            segments_out: 可选输出参数；成功时写入**本次真正改名产出**的分段
                路径列表（入口先清空，失败保持为空）。调用方必须用它而不是
                目录 glob —— 上次导出遗留的旧分段不属于本次结果。

        Returns:
            bool: 是否成功
        """
        if segments_out is not None:
            segments_out.clear()
        if not self.ffmpeg_path:
            self._emit_log('error', 'FFmpeg 未初始化')
            return False
        if (not isinstance(cmd, (list, tuple)) or not cmd
                or not all(isinstance(part, str) for part in cmd)):
            self._emit_log('error', '导出命令格式无效')
            return False
        cmd = list(cmd)
        # 只允许执行已解析的 FFmpeg（调用方不能借 run_command 执行任意 argv）
        if not _same_file(cmd[0], self.ffmpeg_path):
            self._emit_log('error', '导出命令未使用已解析的 FFmpeg，已拒绝执行')
            return False
        opts = opts or ConvertOptions()
        if opts.output_dir:
            validated_root = validate_output_dir(opts.output_dir)
            if validated_root is None:
                self._emit_log('error', f'无效输出目录: {opts.output_dir}')
                return False
        validated_output, _root, error = self._validate_output_target(
            output_file, opts)
        if error:
            self._emit_log('error', error)
            return False
        if _same_file(input_file, validated_output):
            self._emit_log('error', '输出文件不能与输入文件相同，请换一个输出文件名')
            return False
        # 命令自身的输入参数也不能与输出相同（否则 -y 会截断源文件）
        for index, token in enumerate(cmd[:-1]):
            if token == '-i' and _same_file(cmd[index + 1], validated_output):
                self._emit_log('error', '输出文件不能与输入文件相同，请换一个输出文件名')
                return False
        with self._process_lock:
            if self._cancel_event.is_set():
                self._emit_log('error', '上次操作已取消，请重新开始')
                return False
            gen = self._cancel_gen
        if not self._reserve_output(validated_output):
            self._emit_log('error',
                           f'输出文件正在被另一个任务写入，请稍后重试: {output_file}')
            return False
        try:
            return self._run_ffmpeg(
                cmd, input_file, output_file, Path(output_file).suffix.lower(),
                opts, add_to_history, gen,
                progress_duration=progress_duration, owner=owner,
                segments_out=segments_out)
        finally:
            self._release_output(validated_output)

    # ── 临时输出 / 进程收尸辅助 ──

    @staticmethod
    def _unique_temp_output(output_file: str) -> str:
        """在输出文件同目录生成唯一临时文件名（保留扩展名，供 FFmpeg 识别容器）"""
        directory = os.path.dirname(output_file) or '.'
        name = os.path.basename(output_file)
        stem, ext = os.path.splitext(name)
        if not stem:
            stem = 'output'
        for _ in range(20):
            candidate = os.path.join(
                directory, f'.{stem}.mc-tmp-{uuid.uuid4().hex[:12]}{ext}')
            if not os.path.exists(candidate):
                return candidate
        return os.path.join(
            directory, f'.{stem}.mc-tmp-{uuid.uuid4().hex}{ext}')

    @staticmethod
    def _temp_segment_info(final_pattern: str):
        """为分段输出 pattern 生成同目录临时前缀信息"""
        final_pattern = os.path.abspath(final_pattern)
        directory = os.path.dirname(final_pattern) or '.'
        name = os.path.basename(final_pattern)
        final_prefix, suffix = name.split('%03d', 1)
        token = uuid.uuid4().hex[:12]
        temp_prefix = f'.mc-tmp-{token}_{final_prefix}'
        tmp_pattern = os.path.join(directory, f'{temp_prefix}%03d{suffix}')
        return tmp_pattern, {
            'directory': directory,
            'temp_prefix': temp_prefix,
            'suffix': suffix,
            'final_prefix': final_prefix,
        }

    @staticmethod
    def _remove_file(path: str) -> None:
        try:
            if os.path.isfile(path):
                os.unlink(path)
        except OSError as exc:
            logger.warning("删除临时文件失败: %s (%s)", path, exc)

    @staticmethod
    def _close_process_pipes(process) -> None:
        """关闭子进程管道（超时 / 结束收尾用，避免句柄泄漏）"""
        for stream_name in ('stdout', 'stderr', 'stdin'):
            stream = getattr(process, stream_name, None)
            close = getattr(stream, 'close', None)
            if callable(close):
                try:
                    close()
                except (OSError, ValueError):
                    pass

    def _temp_segment_files(self, info) -> List[str]:
        directory = info['directory']
        temp_prefix = info['temp_prefix']
        suffix = info['suffix']
        try:
            return sorted(
                str(path) for path in Path(directory).iterdir()
                if path.name.startswith(temp_prefix) and path.name.endswith(suffix))
        except OSError as exc:
            logger.warning("读取临时分段目录失败: %s (%s)", directory, exc)
            return []

    def _remove_temp_segments(self, info) -> None:
        for path in self._temp_segment_files(info):
            self._remove_file(path)

    def _promote_segments(self, info) -> Optional[List[str]]:
        """把临时分段文件改名为最终命名。

        Returns:
            Optional[List[str]]: 成功时返回本次真正改名产出的最终路径列表
            （空列表表示没有临时文件）；失败返回 ``None``。调用方必须用这个
            列表而不是目录 glob —— glob 会把上次运行遗留的 ``part_009.mp4``
            之类文件也算成本次输出。
        """
        temp_files = self._temp_segment_files(info)
        if not temp_files:
            return []
        directory = info['directory']
        temp_prefix = info['temp_prefix']
        suffix = info['suffix']
        final_prefix = info['final_prefix']
        renamed: List[str] = []
        try:
            for path in temp_files:
                name = os.path.basename(path)
                remainder = name[len(temp_prefix):]
                if suffix and remainder.endswith(suffix):
                    remainder = remainder[:-len(suffix)]
                if not remainder.isdigit():
                    continue
                target = os.path.join(directory, f'{final_prefix}{remainder}{suffix}')
                os.replace(path, target)
                renamed.append(target)
        except OSError as exc:
            logger.error("写入分段输出失败: %s", exc)
            # 已改名的保留（新成品），未改名的临时文件交给 finally 清理
            return None
        return renamed

    def split_segments(self, input_file: str, output_dir: str, seconds: int,
                       prefix: str = 'part') -> List[str]:
        """把导出的成品无损切分成多段（``-f segment -c copy``）

        Args:
            input_file: 已导出的视频
            output_dir: 分段输出目录
            seconds: 每段时长（秒）
            prefix: 文件名前缀

        Returns:
            List[str]: 生成的分段文件（按名称排序）；失败返回空列表
        """
        if not self.ffmpeg_path or not os.path.isfile(input_file):
            return []
        try:
            Path(output_dir).mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            logger.warning("创建分段目录失败: %s", exc)
            return []
        input_abs = os.path.abspath(input_file)
        suffix = Path(input_file).suffix or '.mp4'
        final_pattern = str(Path(output_dir) / f'{prefix}_%03d{suffix}')
        tmp_pattern, segment_info = self._temp_segment_info(final_pattern)
        cmd = [self.ffmpeg_path, '-y', '-i', input_abs, '-c', 'copy',
               '-map', '0', '-f', 'segment',
               '-segment_time', str(max(1, int(seconds))),
               '-reset_timestamps', '1', tmp_pattern]
        process = None
        need_reap = False
        stderr = ''
        try:
            process = subprocess.Popen(
                cmd, stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                text=True, encoding='utf-8', errors='replace',
                **pc.no_window_kwargs())
            self._register_process(process)
            timeout = min(_MAX_TOTAL_TIMEOUT,
                          max(600.0, self.get_duration(input_abs) * 2 + 120))
            _out, stderr = process.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            need_reap = True
            logger.warning("分段导出超时，已终止")
            if process is not None:
                try:
                    process.kill()
                except (OSError, ValueError):
                    pass
            self._emit_log('error', '分段导出超时，已终止（已保留完整文件）')
            return []
        except (OSError, subprocess.SubprocessError, ValueError) as exc:
            need_reap = True
            logger.warning("分段导出失败: %s", exc)
            if process is not None:
                try:
                    if process.poll() is None:
                        process.kill()
                except (OSError, ValueError):
                    pass
            return []
        finally:
            if process is not None:
                self._close_process_pipes(process)
                if need_reap:
                    try:
                        process.wait(timeout=5)
                    except (OSError, subprocess.TimeoutExpired):
                        pass
                self._unregister_process(process)
        if process.returncode != 0:
            self._remove_temp_segments(segment_info)
            self._emit_log('error', '分段导出失败（已保留完整文件）')
            logger.warning("分段导出失败（退出码 %s）: %s",
                           process.returncode,
                           _sanitize_log_text(stderr or '')[-500:])
            return []
        promoted = self._promote_segments(segment_info)
        if promoted is None:
            self._remove_temp_segments(segment_info)
            self._emit_log('error', '分段导出失败（写入分段文件时出错）')
            return []
        self._remove_temp_segments(segment_info)
        files = sorted(promoted)
        self._emit_log('info', f'已切分为 {len(files)} 段: {output_dir}')
        return files

    def extract_subtitles(self, input_file: str, track: int,
                          output_file: str) -> bool:
        """抽取内嵌字幕轨为 SRT（用于烧录或单独保存）

        Args:
            input_file: 源视频
            track: 字幕轨序号（0 起，相对字幕流）
            output_file: 输出 .srt 路径

        Returns:
            bool: 是否成功
        """
        if not self.ffmpeg_path:
            return False
        output_abs = os.path.abspath(output_file)
        temp_output = self._unique_temp_output(output_abs)
        cmd = [self.ffmpeg_path, '-y', '-i', os.path.abspath(input_file),
               '-map', f'0:s:{int(track)}', '-c:s', 'srt', temp_output]
        process = None
        need_reap = False
        stderr = ''
        try:
            process = subprocess.Popen(
                cmd, stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                text=True, encoding='utf-8', errors='replace',
                **pc.no_window_kwargs())
            self._register_process(process)
            _out, stderr = process.communicate(
                timeout=FFMPEG_SUBPROCESS_TIMEOUT)
        except subprocess.TimeoutExpired:
            need_reap = True
            logger.warning("字幕提取超时，已终止")
            if process is not None:
                try:
                    process.kill()
                except (OSError, ValueError):
                    pass
            self._remove_file(temp_output)
            return False
        except (OSError, subprocess.SubprocessError, ValueError) as exc:
            need_reap = True
            logger.warning("字幕提取失败: %s", exc)
            if process is not None:
                try:
                    if process.poll() is None:
                        process.kill()
                except (OSError, ValueError):
                    pass
            self._remove_file(temp_output)
            return False
        finally:
            if process is not None:
                self._close_process_pipes(process)
                if need_reap:
                    try:
                        process.wait(timeout=5)
                    except (OSError, subprocess.TimeoutExpired):
                        pass
                self._unregister_process(process)
        if process.returncode != 0:
            self._remove_file(temp_output)
            logger.warning("字幕提取失败（退出码 %s）: %s",
                           process.returncode,
                           _sanitize_log_text(stderr or '')[-500:])
            self._emit_log('error', '字幕提取失败（可能不是文本字幕轨）')
            return False
        if os.path.isfile(temp_output):
            try:
                os.replace(temp_output, output_abs)
            except OSError as exc:
                logger.warning("写入字幕文件失败: %s (%s)", output_abs, exc)
                self._remove_file(temp_output)
                self._emit_log('error', '字幕提取失败（无法写入目标文件）')
                return False
        elif not os.path.isfile(output_abs):
            # 兼容测试桩 / 外部直接写最终路径的情况；真实 FFmpeg 一定写临时名
            self._emit_log('error', '字幕提取失败（未生成字幕文件）')
            return False
        self._emit_log('info', f'字幕已提取: {output_file}')
        return True

    def estimate_output_size(self, input_file: str, opts: ConvertOptions) -> Optional[float]:
        return self._probe.estimate_output_size(input_file, opts)

    def detect_crop(self, filepath: str) -> Optional[Dict]:
        return self._probe.detect_crop(filepath)

    def extract_thumbnail(self, input_file: str, output_image: str, time_sec: float = 1.0) -> bool:
        return self._probe.extract_thumbnail(input_file, output_image, time_sec)

    def export_file_info(self, input_file: str, output_path: str, format: str = 'txt') -> bool:
        return self._probe.export_file_info(input_file, output_path, format)

    # ── 命令构建委托 ──

    def _build_filter(self, opts: ConvertOptions) -> List[str]:
        return self._cmd_builder.build_filter(opts)

    def _get_gpu_encoder(self, ext: str) -> Optional[str]:
        return self._cmd_builder.get_gpu_encoder(ext)

    def _get_gpu_quality_args(self, quality: int) -> List[str]:
        return self._cmd_builder.get_gpu_quality_args(quality)

    def _map_gpu_preset(self, preset: str) -> Optional[str]:
        return self._cmd_builder.map_gpu_preset(preset)

    def _build_video_opts(self, output_ext: str, opts: ConvertOptions,
                          source_audio_codec: Optional[str] = None) -> List[str]:
        if source_audio_codec:
            return self._cmd_builder.build_video_opts(
                output_ext, opts, source_audio_codec=source_audio_codec)
        return self._cmd_builder.build_video_opts(output_ext, opts)

    def _build_gif_opts(self, opts: ConvertOptions) -> List[str]:
        return self._cmd_builder.build_gif_opts(opts)

    def _build_audio_opts(self, ext: str, opts: ConvertOptions) -> List[str]:
        return self._cmd_builder.build_audio_opts(ext, opts)

    def _build_image_opts(self, output_ext: str, opts: ConvertOptions) -> List[str]:
        return self._cmd_builder.build_image_opts(output_ext, opts)

    def _build_stream_copy_cmd(self, opts: ConvertOptions) -> List[str]:
        return self._cmd_builder.build_stream_copy_cmd(opts)

    def _stream_copy_container_ok(self, input_file: str, output_ext: str) -> bool:
        """目标容器能否承载当前源文件的编码（流复制 ``-c copy``）。

        白名单外的容器（gif）一律拒绝；webm / flv 按缓存的源编码判断，
        编码未知时放行（保持旧行为，由 FFmpeg 报具体封装错误）。
        """
        if output_ext not in _STREAM_COPY_SAFE_EXTS:
            return False
        rules = _STREAM_COPY_CONTAINER_CODECS.get(output_ext)
        if rules is None:
            return True
        try:
            info = self.get_cached_info(input_file)
        except (OSError, ValueError, TypeError):
            info = {}
        if not isinstance(info, dict) or not info:
            return True
        video_ok, audio_ok = rules
        video = str(info.get('codec_name') or '').lower()
        audio = str(info.get('audio_codec') or '').lower()
        if video and video not in video_ok:
            return False
        if audio and audio not in audio_ok:
            return False
        return True

    def _build_img_to_video_cmd(self, input_file: str, opts: ConvertOptions, prefix: List[str]) -> List[str]:
        return self._cmd_builder.build_img_to_video_cmd(input_file, opts, prefix)

    # ── 进度解析委托 ──

    def _parse_time_to_seconds(self, time_str: str) -> float:
        return self._progress.parse_time_to_seconds(time_str)

    def _parse_ffmpeg_progress(self, line: str, total_duration: float) -> Optional[int]:
        return self._progress.parse_progress(line, total_duration)

    # ── 输出文件判定 / 失败诊断 ──

    @staticmethod
    def _output_snapshot(path: str):
        """记录输出文件的 (大小, mtime) 快照；文件不存在返回 None（兼容旧调用 / 测试）"""
        try:
            st = os.stat(path)
        except OSError:
            return None
        return (st.st_size, st.st_mtime_ns)

    @staticmethod
    def _output_state(path: str, output_lines=None) -> str:
        """输出文件三态：``missing``（不存在）/ ``empty``（空壳）/ ``ok``。

        FFmpeg 在「没有编码任何帧」时（``-ss`` 超过时长、``-t 0``、滤镜无输出）
        仍以返回码 0 退出，只写一个容器头（MP4 实测 262 字节），并在 stderr 打印
        ``Output file is empty, nothing was encoded``。区分「从未创建」与
        「创建了但是空壳」很关键：前者是测试桩 / 旧调用直接写最终路径的兼容场景，
        后者必须判失败，否则空壳会 ``os.replace`` 覆盖用户既有成品。

        判据：stderr 出现空输出标记 → ``empty``；否则只要文件非空即 ``ok``。
        体积不作为独立判据 —— 测试桩 / 极小合法输出（如单帧图片）本就可能很小，
        硬性体积阈值会误伤；真正的空壳一定会伴随 stderr 标记。
        """
        try:
            st = os.stat(path)
        except OSError:
            return 'missing'
        if st.st_size <= 0:
            return 'empty'
        if output_lines:
            for line in output_lines:
                if isinstance(line, str) and any(
                        marker in line for marker in _EMPTY_OUTPUT_MARKERS):
                    return 'empty'
        return 'ok'

    @staticmethod
    def _output_produced(path: str, snapshot) -> bool:
        """判断本次运行是否真的写出了输出文件（兼容旧调用 / 测试；生产走 `_output_state`）"""
        if MediaConverter._output_state(path) != 'ok':
            return False
        st = os.stat(path)
        if snapshot is None:
            return True
        return (st.st_size, st.st_mtime_ns) != snapshot

    @staticmethod
    def _wait_returncode(process, timeout: float = 60.0) -> Optional[int]:
        """等待 FFmpeg 退出并取回返回码。

        读取线程在管道 EOF 时先结束，此时 `process.returncode` 仍可能是 None；
        必须显式 ``wait()`` 才能拿到真实返回码 —— 否则会把"已经转换成功"
        误判成"转换失败，返回码: None"（本项目的已知缺陷）。
        """
        returncode = None
        try:
            returncode = process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            logger.warning("FFmpeg 输出已结束但进程未退出，强制终止")
            try:
                process.kill()
                returncode = process.wait(timeout=5)
            except (OSError, subprocess.TimeoutExpired):
                returncode = None
        except (OSError, ValueError):
            returncode = None
        if returncode is None:
            returncode = getattr(process, 'returncode', None)
        return returncode

    @staticmethod
    def _explain_failure(output_lines, returncode: Optional[int]) -> str:
        """按 FFmpeg 输出关键字给出中文可读的失败原因"""
        text = '\n'.join(output_lines or [])
        for pattern, hint in _FAILURE_HINTS:
            if pattern.search(text):
                return hint
        if returncode is None:
            return 'FFmpeg 进程未返回状态（可能被系统或安全软件终止）'
        return 'FFmpeg 未能完成转换（详见下方 FFmpeg 输出）'

    def _report_failure(self, cmd: List[str], output_file: str, returncode: Optional[int],
                        output_lines, produced: bool,
                        failure_sink: Optional[Dict] = None,
                        on_log: Optional[Callable] = None) -> str:
        """把失败原因同时送到日志面板与日志文件（日志必须具体、可排查）

        Args:
            cmd: 实际执行的 FFmpeg 命令
            output_file: 输出文件路径
            returncode: FFmpeg 返回码（None 表示取不到）
            output_lines: FFmpeg 输出行（含错误行）
            produced: 输出文件是否已生成
            failure_sink: 可选的诊断信息载体，供调用方决定是否回退 CPU 重试
            on_log: 可选的日志回调快照（由 ``_run_ffmpeg`` 传入，保证线程安全与异常隔离）

        Returns:
            str: 中文原因摘要
        """
        emit = on_log or self._emit_log
        safe_lines = [_sanitize_log_text(line) for line in (output_lines or [])]
        explanation = self._explain_failure(output_lines, returncode)
        rc_text = '未知' if returncode is None else str(returncode)
        if failure_sink is not None:
            failure_sink.update({
                'returncode': returncode,
                'explanation': explanation,
                'lines': list(safe_lines),
                'produced': produced,
            })
        emit('error', f'转换失败: {explanation}')
        emit('error', f'FFmpeg 返回码: {rc_text}')
        shown = [line for line in safe_lines
                 if not any(key in line for key in ('frame=', 'size=', 'time=', 'out_time_ms'))]
        for line in shown[-5:]:
            emit('error', line)
        if produced:
            emit('warning',
                 f'注意: 输出文件已生成但 FFmpeg 报错，文件可能不完整: {output_file}')

        try:
            size_text = f'{os.path.getsize(output_file) / 1024 / 1024:.2f} MB'
        except OSError:
            size_text = '不存在或无法读取'
        body = '\n'.join(shown[-_FAILURE_TAIL_LINES:]) or '(无输出)'
        log_path = history_dir() / 'converter.log'
        logger.error(
            "转换失败\n"
            f"  返回码: {rc_text}\n"
            f"  原因: {explanation}\n"
            f"  命令: {_sanitize_log_text(_format_cmd(cmd), 0)}\n"
            f"  输出文件: {_sanitize_log_text(output_file, 0)}（{size_text}）\n"
            f"  FFmpeg 输出（最后 {_FAILURE_TAIL_LINES} 行）:\n{body}"
        )
        emit('warning', f'完整命令与错误输出已写入日志: {log_path}')
        return explanation

    @staticmethod
    def _cleanup_partial_output(output_file: str, snapshot) -> None:
        """删除本次运行新建的半成品输出（取消 / 失败 / 超时）。

        运行前已存在的文件不删：那时旧内容已被 ``-y`` 覆盖，删除只会让用户
        失去更多；新建的文件则是纯半成品，留着会被误当成成品。

        注意：``_run_ffmpeg`` 正常路径已改为「临时输出 + 成功后 os.replace」，
        旧输出不再被 ``-y`` 截断；本方法保留给未走临时名时的旧行为与测试。
        """
        if snapshot is not None:
            return
        try:
            if os.path.isfile(output_file):
                os.unlink(output_file)
                logger.info("已删除未完成的输出文件: %s", output_file)
        except OSError as exc:
            logger.warning("删除未完成的输出文件失败: %s (%s)", output_file, exc)

    @staticmethod
    def _normalize_command_paths(cmd: List[str], output_token: str) -> List[str]:
        """规范化执行命令里的输入/输出路径（防 ``-`` 开头被当选项 / 依赖 CWD）"""
        result = list(cmd)
        for index in range(len(result) - 1):
            if result[index] != '-i':
                continue
            value = result[index + 1]
            if not isinstance(value, str) or not value or value == '-':
                continue
            # 只跳过 lavfi 风格的伪输入（形如 ``lavfi=...`` / ``movie=...``）；
            # 普通文件名里也可能含 ``=``（如 ``a=b.mp4``），不能因此留成相对路径。
            head = value.split('=', 1)[0].lower() if '=' in value else ''
            if head in ('lavfi', 'movie', 'amovie', 'concat'):
                continue
            if value.startswith('concat:'):
                continue
            result[index + 1] = os.path.abspath(value)
        if result:
            result[-1] = output_token
        return result

    def _prepare_exec_command(self, cmd: List[str], output_file: str):
        """把命令的输出目标改写到同目录唯一临时名。

        返回 ``(执行命令, 临时文件路径, 分段临时信息)``；无法安全识别输出参数
        （例如命令尾部不是输出文件也不匹配分段 pattern）时返回 ``None``，
        调用方退回旧行为（直接写最终路径）。
        """
        if not cmd or not isinstance(cmd[-1], str) or not cmd[-1]:
            return None
        last = cmd[-1]
        output_abs = os.path.abspath(output_file)
        if '%03d' in last:
            check_path = os.path.abspath(last.replace('%03d', '000', 1))
            if os.path.normcase(check_path) != os.path.normcase(output_abs):
                return None
            tmp_pattern, info = self._temp_segment_info(last)
            exec_cmd = self._normalize_command_paths(cmd, tmp_pattern)
            return exec_cmd, None, info
        if os.path.normcase(os.path.abspath(last)) != os.path.normcase(output_abs):
            return None
        temp_path = self._unique_temp_output(output_abs)
        exec_cmd = self._normalize_command_paths(cmd, temp_path)
        return exec_cmd, temp_path, None

    def _promote_temp_output(self, temp_path: str, output_file: str,
                             failure_sink: Optional[Dict] = None) -> bool:
        """把临时输出原子替换到调用方路径；失败时保留旧文件并返回 False"""
        try:
            os.replace(temp_path, output_file)
        except OSError as exc:
            logger.error("写入输出文件失败: %s -> %s (%s)",
                         temp_path, _sanitize_log_text(output_file, 0), exc)
            self._emit_log(
                'error',
                f'无法写入输出文件（可能被占用或权限不足）: {output_file}')
            if failure_sink is not None:
                failure_sink.update({
                    'returncode': None,
                    'explanation': '输出文件无法写入（请检查路径、权限与磁盘空间）',
                    'lines': ['error opening output file: permission denied'],
                    'produced': False,
                })
            self._remove_file(temp_path)
            return False
        return True

    def _run_ffmpeg(self, cmd: List[str], input_file: str, output_file: str,
                    output_ext: str, opts: ConvertOptions, add_to_history: bool = True,
                    gen: Optional[int] = None,
                    failure_sink: Optional[Dict] = None,
                    progress_duration: Optional[float] = None,
                    owner=None,
                    segments_out: Optional[List[str]] = None) -> bool:
        """执行 FFmpeg 并回收结果。

        输出保护（P1 #4）：命令的输出目标会被改写到同目录唯一临时名，成功后再
        ``os.replace`` 到调用方路径；失败 / 取消 / 超时只清理临时文件，运行前
        已存在的旧输出原样保留。分段 pattern 同样先写临时前缀、成功后改名。
        回调在入口处加锁快照，逐次调用隔离异常；输出行进入 UI / 日志前统一清洗
        控制字符，错误行有界收集。

        ``segments_out`` 传入时，入口先清空，分段成功后只填入本次改名的路径；
        不会把目录里上次遗留的旧分段计入结果（也不删除它们）。
        """
        if segments_out is not None:
            segments_out.clear()
        process = None
        reader_thread = None
        keep_output = False
        started = False
        temp_path: Optional[str] = None
        segment_info: Optional[dict] = None
        promoted_segments: List[str] = []
        on_log, on_progress, on_progress_pct, on_eta = self._snapshot_callbacks()

        def emit_log(level: str, message: str) -> None:
            self._invoke_callback(on_log, 'on_log', level,
                                  _sanitize_log_text(message, 4000))

        def emit_progress(line: str) -> None:
            self._invoke_callback(on_progress, 'on_progress',
                                  _sanitize_log_text(line, _MAX_LOG_LINE_CHARS))

        def emit_pct(pct: int) -> None:
            self._invoke_callback(on_progress_pct, 'on_progress_pct', pct)

        def emit_eta(eta: str) -> None:
            self._invoke_callback(on_eta, 'on_eta', eta)

        try:
            if self._cancellation_requested(gen, owner):
                return False
            exec_input = os.path.abspath(input_file) if input_file else input_file
            total_duration = self.get_duration(exec_input)
            if progress_duration is not None and progress_duration > 0:
                total_duration = float(progress_duration)
            if opts.trim_duration:
                parsed = self._progress.parse_time_to_seconds(opts.trim_duration)
                if parsed > 0:
                    total_duration = parsed
            if total_duration <= 0 and Path(input_file).suffix.lower() in IMAGE_EXTS:
                total_duration = 5.0

            logger.debug("FFmpeg 命令: %s", _sanitize_log_text(_format_cmd(cmd), 0))
            prepared = self._prepare_exec_command(cmd, output_file)
            if prepared is not None:
                exec_cmd, temp_path, segment_info = prepared
            else:
                # 命令尾部既不是 output_file 也不匹配分段 pattern：说明调用方
                # 声明的目标路径与实际写入路径不一致。此时直接执行原命令会绕过
                # validate_output_path / output_dir 约束（可写到任意路径），
                # 因此拒绝执行而不是退回旧行为。
                emit_log('error',
                         '导出命令的输出参数与声明的目标路径不一致，已拒绝执行')
                logger.error(
                    "拒绝执行：命令尾部输出参数与 output_file 不一致\n"
                    f"  声明输出: {_sanitize_log_text(output_file, 0)}\n"
                    f"  命令尾部: {_sanitize_log_text(str(cmd[-1]) if cmd else '', 0)}")
                return False
            # _prepare_exec_command() 已保证成功必定走临时输出（temp_path 或
            # segment_info 二选一），不再有直接写最终路径的旧分支。

            with self._process_lock:
                if (self._cancel_event.is_set()
                        or (gen is not None and gen != self._cancel_gen)
                        or (owner is not None and owner in self._cancelled_owners)):
                    return False
                process = subprocess.Popen(
                    exec_cmd, stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                    text=True, encoding='utf-8', errors='replace',
                    **pc.no_window_kwargs()
                )
                self._active_processes.add(process)
                if owner is not None:
                    self._process_owners[process] = owner
                else:
                    self._process_owners.pop(process, None)
                started = True

            error_lines: deque[str] = deque(maxlen=_MAX_ERROR_LINES)
            tail_lines: deque[str] = deque(maxlen=80)

            # 用独立读取线程消费 stdout 管道，主线程以非阻塞方式取行，
            # 这样 ffmpeg 挂起（管道保持打开、不再输出）时超时仍能触发。
            line_queue: Queue = Queue()
            draining = False

            def _drain_stdout():
                try:
                    stdout = process.stdout
                    if stdout is not None:
                        for line in stdout:
                            line_queue.put(line)
                except (OSError, ValueError):
                    pass
                finally:
                    line_queue.put(None)

            reader_thread = threading.Thread(target=_drain_stdout, daemon=True)
            reader_thread.start()

            max_wait = _initial_timeout(total_duration)
            # 首次等待给足（短任务至少 600s，长任务 ×10）；一旦收到进度行就按
            # 「无进度 180s」续期。这样慢但健康的转码（4K/HEVC slow、滤镜初始化慢）
            # 不会被初始阈值误杀，真正挂死的进程也会在最后一次进度输出 3 分钟后终止。
            # 同时受绝对运行时间上限约束，防止无限续期永久占用队列槽位。
            stall_timeout = 180.0
            started_at = time.monotonic()
            deadline = started_at + max_wait
            absolute_deadline = started_at + _MAX_TOTAL_TIMEOUT
            timed_out = False
            hit_absolute = False

            while True:
                try:
                    line = line_queue.get(timeout=0.05 if draining else 0.1)
                except Empty:
                    if draining:
                        break
                    if process.poll() is not None:
                        # 进程已退出：等读线程把管道剩余行投递完再收尾，
                        # 否则快速失败时真正的错误尾行会丢失
                        reader_thread.join(timeout=2.0)
                        draining = True
                        continue
                    now = time.monotonic()
                    if now >= absolute_deadline:
                        timed_out = True
                        hit_absolute = True
                        break
                    if now >= deadline:
                        timed_out = True
                        break
                    continue
                if line is None:
                    break
                line = _sanitize_log_text(line, _MAX_LOG_LINE_CHARS).strip()
                if not line:
                    continue
                tail_lines.append(line)
                if any(x in line for x in ['frame=', 'size=', 'time=', 'out_time_ms']):
                    deadline = min(max(deadline, time.monotonic() + stall_timeout),
                                   absolute_deadline)
                    emit_progress(line)
                    pct = self._progress.parse_progress(line, total_duration)
                    if pct is not None:
                        emit_pct(pct)
                    eta = self._progress.compute_eta(line, total_duration)
                    if eta:
                        emit_eta(eta)
                elif _FFMPEG_ERROR_RE.search(line):
                    error_lines.append(line)
                    emit_log('error', line)

            if timed_out:
                if hit_absolute:
                    timeout_message = (
                        f'转换超时（已超过最长运行时间上限 '
                        f'{int(_MAX_TOTAL_TIMEOUT)}s），已终止')
                else:
                    timeout_message = f'转换超时 ({max_wait}s 未完成且无进度输出)，已终止'
                if failure_sink is not None:
                    failure_sink.update({'returncode': None, 'timed_out': True,
                                         'explanation': '转换超时', 'lines': list(tail_lines),
                                         'produced': False})
                emit_log('error', timeout_message)
                logger.error(
                    "FFmpeg 执行超时，强制终止\n"
                    f"  原因: {timeout_message}\n"
                    f"  命令: {_sanitize_log_text(_format_cmd(cmd), 0)}\n"
                    f"  最后输出:\n" + '\n'.join(list(tail_lines)[-10:])
                )
                try:
                    process.kill()
                except (OSError, subprocess.TimeoutExpired):
                    pass
                try:
                    process.wait(timeout=5)
                except (OSError, subprocess.TimeoutExpired):
                    pass
                return False

            # 关键修复：读取线程先于进程回收结束，必须显式 wait() 才能拿到
            # 真实返回码；否则成功转换也会被判成"返回码: None"。
            returncode = self._wait_returncode(process)

            if self._cancellation_requested(gen, owner):
                emit_log('warning', '转换已取消')
                logger.info("转换已取消，未写入历史记录")
                return False

            if returncode == 0:
                if temp_path is not None:
                    state = self._output_state(temp_path, list(tail_lines))
                    if state == 'ok':
                        if not self._promote_temp_output(
                                temp_path, output_file, failure_sink):
                            return False
                    elif state == 'empty':
                        # FFmpeg 以 rc==0 退出却只写了容器头（没编码任何帧）：
                        # 绝不能把这个空壳 os.replace 到用户路径覆盖既有成品。
                        self._remove_file(temp_path)
                        emit_log('error',
                                 '转换失败: FFmpeg 未编码任何帧（输出为空），'
                                 '请检查起始时间 / 时长 / 滤镜参数是否超出源文件范围')
                        self._report_failure(
                            cmd, output_file, returncode,
                            list(tail_lines) + ['Output file is empty, nothing was encoded'],
                            False, failure_sink=failure_sink, on_log=emit_log)
                        return False
                    else:
                        # state == 'missing'：FFmpeg 以 rc==0 退出却未生成任何临时输出。
                        # 不能当作成功（历史 / UI 会指向不存在的文件），也不触碰旧成品。
                        self._remove_file(temp_path)
                        emit_log('error',
                                 '转换失败: FFmpeg 返回码 0 但未生成输出文件')
                        self._report_failure(
                            cmd, output_file, returncode,
                            list(tail_lines) + ['Output file was not created'],
                            False, failure_sink=failure_sink, on_log=emit_log)
                        return False
                elif segment_info is not None:
                    promoted = self._promote_segments(segment_info)
                    if promoted is None:
                        if failure_sink is not None:
                            failure_sink.update({
                                'returncode': None,
                                'explanation': '输出文件无法写入（请检查路径、权限与磁盘空间）',
                                'lines': ['error opening output file: permission denied'],
                                'produced': False,
                            })
                        self._remove_temp_segments(segment_info)
                        emit_log('error', '写入分段输出失败（请检查路径、权限与磁盘空间）')
                        return False
                    if not promoted:
                        # 分段命令 rc==0 但没有生成任何临时分段文件：同样必须判失败。
                        self._remove_temp_segments(segment_info)
                        emit_log('error',
                                 '转换失败: FFmpeg 返回码 0 但未生成任何分段输出文件')
                        self._report_failure(
                            cmd, output_file, returncode,
                            list(tail_lines) + ['No segment output files were created'],
                            False, failure_sink=failure_sink, on_log=emit_log)
                        return False
                    promoted_segments = promoted
                    self._remove_temp_segments(segment_info)
                try:
                    size = os.path.getsize(output_file) / 1024 / 1024
                except OSError as e:
                    emit_log('error', f'转换失败: 无法读取输出文件（{e}）')
                    logger.error(
                        "输出文件无法读取: %s (%s)",
                        _sanitize_log_text(output_file, 0),
                        _sanitize_log_text(e, 0))
                    self._report_failure(
                        cmd, output_file, returncode,
                        list(tail_lines) + [f'cannot read output file: {e}'],
                        False, failure_sink=failure_sink, on_log=emit_log)
                    return False
                emit_log('info', f'转换成功: {size:.2f} MB')
                logger.info("转换成功: %s -> %s (%.2f MB)",
                            _sanitize_log_text(exec_input, 0),
                            _sanitize_log_text(output_file, 0), size)
                # 成品已经生成：先保底保留输出，再写历史 —— 历史写入失败
                # 不能把成功结果吞成「转换失败」并让 finally 删掉成品。
                keep_output = True
                if add_to_history:
                    self._record_history(exec_input, output_ext, opts, output_file)
                if segments_out is not None:
                    segments_out.extend(promoted_segments)
                return True

            # P2 #9：returncode 为 None（无法确认退出状态）一律按失败处理，
            # 不能凭「输出文件存在」把截断 / 半成品文件记成成功；输出全部走
            # 临时名，失败时绝不把未完成品当成产物。
            self._report_failure(cmd, output_file, returncode,
                                 list(tail_lines) + list(error_lines), False,
                                 failure_sink=failure_sink, on_log=emit_log)
            return False
        except (OSError, subprocess.SubprocessError, ValueError, RuntimeError, TypeError, AttributeError) as e:
            emit_log('error', f'错误: {e}')
            logger.error("FFmpeg 执行错误: %s", _sanitize_log_text(e, 0), exc_info=True)
            return False
        finally:
            if process is not None:
                try:
                    if process.poll() is None:
                        try:
                            process.terminate()
                        except OSError:
                            pass
                        try:
                            process.wait(timeout=3)
                        except (OSError, subprocess.TimeoutExpired):
                            try:
                                process.kill()
                            except OSError:
                                pass
                            try:
                                process.wait(timeout=5)
                            except (OSError, subprocess.TimeoutExpired):
                                pass
                except (OSError, ValueError):
                    pass
                stdout = getattr(process, 'stdout', None)
                if stdout is not None and hasattr(stdout, 'close'):
                    try:
                        stdout.close()
                    except (OSError, ValueError):
                        pass
                if reader_thread is not None and reader_thread.is_alive():
                    reader_thread.join(timeout=2)
                with self._process_lock:
                    self._active_processes.discard(process)
                    self._process_owners.pop(process, None)
            if started and not keep_output:
                if temp_path is not None:
                    self._remove_file(temp_path)
                elif segment_info is not None:
                    self._remove_temp_segments(segment_info)

    def _record_history(self, input_file: str, output_ext: str,
                        opts: ConvertOptions, output_file: str) -> None:
        """写一条转换历史；失败只记日志，绝不影响已成功产出的成品。"""
        try:
            self.history.add_record(
                input_file, output_ext.replace('.', ''), opts, output_file)
        except (OSError, ValueError, TypeError, RuntimeError, AttributeError) as exc:
            logger.warning("写入转换历史失败（不影响转换结果）: %s",
                           _sanitize_log_text(exc, 0))

    @staticmethod
    def _strip_extra_args(args: List[str], extra_args: List[str]) -> List[str]:
        """移除 builder 已追加的 extra_args（由 converter 统一放到 -map_metadata 之后）"""
        if not extra_args:
            return list(args)
        result: List[str] = []
        index = 0
        size = len(extra_args)
        while index < len(args):
            if args[index:index + size] == extra_args:
                index += size
                continue
            result.append(args[index])
            index += 1
        return result

    def build_command(self, input_file: str, output_file: str,
                      opts: Optional[ConvertOptions] = None) -> Optional[List[str]]:
        """构建 FFmpeg 命令（不执行），返回命令列表或 None

        校验：输入必须是普通文件（目录不算）、输出扩展名必须在白名单内、输出
        不能与输入是同一文件（含硬链接）、``opts.output_dir`` 给出的允许根必须
        真正约束输出路径。路径统一规范化为绝对路径（避免 ``-`` 开头被当选项 /
        依赖进程 CWD）。
        """
        if not self.ffmpeg_path:
            return None
        opts = opts or ConvertOptions()
        input_abs, output_abs, error = self._resolve_io_paths(
            input_file, output_file, opts)
        if error:
            logger.warning("无法构建命令: %s", _sanitize_log_text(error, 0))
            return None
        if not os.path.isfile(input_abs):
            return None
        if _same_file(input_abs, output_abs):
            logger.warning("输出文件不能与输入文件相同，请换一个输出文件名")
            return None
        input_file = input_abs
        output_file = output_abs
        replace_audio = (os.path.abspath(opts.replace_audio_file)
                         if opts.replace_audio_file else '')
        extra_args = validate_extra_args(opts.extra_args)

        input_path = Path(input_file)
        output_path = Path(output_file)
        input_ext = input_path.suffix.lower()
        output_ext = output_path.suffix.lower()

        is_video_input = input_ext in VIDEO_EXTS or input_ext == '.gif'
        # .gif 是动图/视频输入：不能走 image2（-loop 1）分支，否则 FFmpeg 报
        # "Option loop not found"（gif demuxer 只有 ignore_loop）。
        is_image_input = input_ext in IMAGE_EXTS and input_ext != '.gif'
        is_video_output = output_ext in VIDEO_EXTS or output_ext == '.gif'
        is_image_output = output_ext in IMAGE_EXTS
        is_audio_output = output_ext in AUDIO_EXTS

        if opts.replace_audio_file and is_video_output:
            # 替换音轨走 -c:v copy，画面滤镜（裁剪/缩放/旋转/帧率）无法生效。
            # 用户同时设了这些参数时明确告警，避免「改了参数却没生效」的困惑。
            dropped = []
            if opts.crop_w or opts.crop_h or opts.crop_x or opts.crop_y:
                dropped.append('裁剪')
            if opts.width or opts.height:
                dropped.append('缩放')
            if opts.rotate:
                dropped.append('旋转')
            if opts.fps:
                dropped.append('帧率')
            if opts.flip_h or opts.flip_v:
                dropped.append('翻转')
            if dropped:
                self._emit_log(
                    'warning',
                    '替换音频模式下视频流直接复制，以下画面参数不会生效：'
                    + ' / '.join(dropped))
            # 替换音轨：-ss 是输入选项，必须同时作用于两条输入，否则新音轨从 0 开始、
            # 与裁剪后的视频错位；-t 放到输出侧统一限制两条流的时长。
            cmd = [self.ffmpeg_path, '-y']
            if opts.start_time:
                cmd.extend(['-ss', opts.start_time])
            cmd.extend(['-i', input_file])
            if opts.start_time:
                cmd.extend(['-ss', opts.start_time])
            cmd.extend(['-i', replace_audio,
                        '-c:v', 'copy', '-c:a', 'copy',
                        '-map', '0:v:0', '-map', '1:a:0', '-map_metadata', '0'])
            if opts.trim_duration:
                cmd.extend(['-t', opts.trim_duration])
            cmd.extend(['-shortest'])
            # extra_args 紧邻输出路径：用户显式 -map_metadata / -map_chapters
            # 必须能覆盖前面的 -map_metadata 0（旧实现被尾部默认值静默覆盖）。
            cmd.extend(extra_args)
            cmd.append(output_file)
            return cmd

        cmd = [self.ffmpeg_path, '-y']
        if is_video_input and is_video_output and opts.use_gpu and self.hwaccel:
            device = self._vaapi_device()
            if device:
                cmd.extend(['-vaapi_device', device])
            cmd.extend(['-hwaccel', self.hwaccel])
            if str(self.hwaccel).lower() == 'qsv':
                cmd.extend(['-hwaccel_output_format',
                            self._qsv_output_format(opts, output_ext)])
        if opts.start_time:
            cmd.extend(['-ss', opts.start_time])
        if opts.trim_duration:
            cmd.extend(['-t', opts.trim_duration])
        cmd.extend(['-i', input_file])

        if opts.stream_copy and is_video_output and not is_image_input:
            if not self._stream_copy_container_ok(input_file, output_ext):
                # gif 无法承载常见视频编码；webm / flv 也会拒绝与容器不兼容的
                # 源编码（如 H.264 -> webm），避免让 FFmpeg 抛难懂的封装错误。
                self._emit_log(
                    'error',
                    f'目标容器 {output_ext} 不支持当前源的流复制（不重编码），'
                    '请关闭「流复制」或改用 MP4 / MKV / MOV 等容器')
                return None
            cmd.extend(self._strip_extra_args(
                self._build_stream_copy_cmd(opts), extra_args))
            cmd.extend(extra_args)
            cmd.append(output_file)
            return cmd

        if is_video_output:
            if is_image_input:
                prefix = [self.ffmpeg_path, '-y']
                if opts.use_gpu and self.hwaccel:
                    device = self._vaapi_device()
                    if device:
                        prefix.extend(['-vaapi_device', device])
                    prefix.extend(['-hwaccel', self.hwaccel])
                if opts.start_time:
                    prefix.extend(['-ss', opts.start_time])
                cmd = self._build_img_to_video_cmd(input_file, opts, prefix)
                cmd = self._strip_extra_args(cmd, extra_args)
                cmd.extend(['-map_metadata', '0'])
                cmd.extend(extra_args)
                cmd.append(output_file)
                return cmd
            else:
                source_audio_codec = ''
                try:
                    info = self.get_cached_info(input_file)
                except (OSError, ValueError, TypeError):
                    info = {}
                if isinstance(info, dict):
                    source_audio_codec = str(info.get('audio_codec') or '')
                cmd.extend(self._strip_extra_args(
                    self._build_video_opts(
                        output_ext, opts, source_audio_codec),
                    extra_args))
        elif is_image_output:
            if is_video_input:
                if not opts.start_time:
                    cmd.extend(['-ss', '00:00:00'])
                # 单帧图片：-frames:v 替代已弃用的 -vframes，-update 1 避免
                # image2 muxer 报「filename 不含序列模式」告警并走序列逻辑。
                cmd.extend(['-frames:v', '1', '-an', '-update', '1'])
            cmd.extend(self._strip_extra_args(
                self._build_image_opts(output_ext, opts), extra_args))
        elif is_audio_output:
            if is_video_input:
                cmd.extend(['-vn'])
            cmd.extend(self._strip_extra_args(
                self._build_audio_opts(output_ext, opts), extra_args))

        cmd.extend(['-map_metadata', '0'])
        cmd.extend(extra_args)
        cmd.append(output_file)
        return cmd

    def convert(self, input_file: str, output_file: str,
                opts: Optional[ConvertOptions] = None, add_to_history: bool = True,
                owner=None) -> bool:
        with self._process_lock:
            if self._cancel_event.is_set():
                self._emit_log('error', '上次操作已取消，请重新开始')
                return False
            gen = self._cancel_gen
        if not self.ffmpeg_path:
            self._emit_log('error', 'FFmpeg 未初始化，请先调用 init()')
            return False
        opts = opts or ConvertOptions()
        input_abs, output_abs, error = self._resolve_io_paths(
            input_file, output_file, opts)
        if error:
            self._emit_log('error', error)
            return False
        if not os.path.isfile(input_abs):
            self._emit_log('error', f'文件不存在: {input_file}')
            return False
        if _same_file(input_abs, output_abs):
            # -y 会覆盖源文件，属于不可恢复的数据丢失（GUI 正常命名不会撞，
            # 但 API / 自定义路径可能）
            self._emit_log('error', '输出文件不能与输入文件相同，请换一个输出文件名')
            return False
        if opts.replace_audio_file and not os.path.isfile(
                os.path.abspath(opts.replace_audio_file)):
            self._emit_log('error', f'替换音轨文件不存在: {opts.replace_audio_file}')
            return False
        if not self._reserve_output(output_abs):
            self._emit_log('error',
                           f'输出文件正在被另一个任务写入，请稍后重试: {output_file}')
            return False
        try:
            return self._convert_reserved(
                input_abs, output_abs, opts, add_to_history, gen, owner)
        finally:
            self._release_output(output_abs)

    def _convert_reserved(self, input_abs: str, output_abs: str,
                          opts: ConvertOptions, add_to_history: bool,
                          gen: int, owner=None) -> bool:
        """在已登记在途输出之后执行转换（含 GPU 失败后的 CPU 重试）"""

        input_ext = Path(input_abs).suffix.lower()
        output_ext = Path(output_abs).suffix.lower()
        is_video_input = input_ext in VIDEO_EXTS or input_ext == '.gif'
        is_image_input = input_ext in IMAGE_EXTS and input_ext != '.gif'
        is_video_output = output_ext in VIDEO_EXTS or output_ext == '.gif'
        is_image_output = output_ext in IMAGE_EXTS
        is_audio_output = output_ext in AUDIO_EXTS

        if opts.replace_audio_file and is_video_output:
            self._emit_log('info', '替换音频模式')
        elif opts.stream_copy and is_video_output and not is_image_input:
            self._emit_log('info', '流复制模式（不重编码）')
        elif is_video_output and is_image_input:
            self._emit_log('info', '图片转视频模式')
        elif is_image_output and is_video_input:
            self._emit_log('info', '视频转图片模式（提取第一帧）')
        elif is_audio_output and is_video_input:
            self._emit_log('info', '视频提取音频模式')

        if opts.use_gpu and not self.gpu_status.usable:
            # 用户勾了 GPU 加速但硬件编码不可用：必须说清楚为什么回退 CPU（只提示一次）
            self._warn_gpu_unusable_once()

        cmd = self.build_command(input_abs, output_abs, opts)
        if cmd is None:
            self._emit_log('error', '无法构建命令')
            return False
        failure: Dict = {}
        run_kwargs: Dict[str, Any] = {'failure_sink': failure}
        if owner is not None:
            run_kwargs['owner'] = owner
        ok = self._run_ffmpeg(cmd, input_abs, output_abs,
                              output_ext, opts, add_to_history, gen,
                              **run_kwargs)
        if ok or not opts.use_gpu:
            return ok
        return self._retry_with_cpu(cmd, failure, input_abs, output_abs,
                                    output_ext, opts, add_to_history, gen,
                                    owner=owner)

    def _retry_with_cpu(self, gpu_cmd: List[str], failure: Dict, input_file: str,
                        output_file: str, output_ext: str, opts: ConvertOptions,
                        add_to_history: bool, gen: Optional[int],
                        owner=None) -> bool:
        """GPU 路径失败后自动用 CPU 重试一次。

        现实里"编码器检测通过、实际转换却失败"很常见（硬件解码不兼容当前视频、
        显卡被占用、驱动 bug 等）。旧行为直接报失败，用户只能自己关掉 GPU 重来；
        这里在确认失败与硬件加速有关且换 CPU 有意义时自动重试，避免白折腾。

        Returns:
            bool: 重试结果；不满足重试条件时返回 False
        """
        if failure.get('timed_out'):
            return False
        if self._cancellation_requested(gen, owner):
            return False
        if not _command_uses_gpu(gpu_cmd):
            # 命令里根本没有硬件解码/编码参数（例如选了 GPU 但输出容器不支持
            # 硬件编码）：换 CPU 只会得到同一条软件命令，重试没有意义。
            return False
        output_text = '\n'.join(failure.get('lines') or [])
        if _NO_GPU_RETRY_RE.search(output_text):
            # 磁盘/权限/输入文件本身的问题，换 CPU 也一样失败
            return False

        fallback_opts = self._cpu_fallback_opts(opts)
        fallback_cmd = self.build_command(input_file, output_file, fallback_opts)
        if fallback_cmd is None:
            return False
        if self._cancellation_requested(gen, owner):
            return False

        logger.warning(
            "GPU 硬件加速转换失败，自动改用 CPU 重试\n"
            f"  GPU 命令: {_sanitize_log_text(_format_cmd(gpu_cmd), 0)}\n"
            f"  CPU 命令: {_sanitize_log_text(_format_cmd(fallback_cmd), 0)}\n"
            f"  失败原因: {failure.get('explanation', '')}"
        )
        self._emit_log('warning', 'GPU 硬件加速转换失败，已自动改用 CPU 重新转换…')
        retry_kwargs = {}
        if owner is not None:
            retry_kwargs['owner'] = owner
        ok = self._run_ffmpeg(fallback_cmd, input_file, output_file,
                              output_ext, fallback_opts, add_to_history, gen,
                              **retry_kwargs)
        if ok:
            self._emit_log('info', '已使用 CPU 编码完成转换')
        else:
            self._emit_log('error', 'CPU 编码重试同样失败，请检查上面的 FFmpeg 错误输出')
        return ok

    @staticmethod
    def _cpu_fallback_opts(opts: ConvertOptions) -> ConvertOptions:
        """生成 CPU 回退参数：关闭 GPU，并清除用户显式选择的硬件编码器"""
        codec = None if (opts.codec or '').lower() in _GPU_CODEC_NAMES else opts.codec
        return dataclass_replace(opts, use_gpu=False, codec=codec)

    def get_default_opts(self, target_format: str, media_type: str = 'video') -> ConvertOptions:
        if media_type == 'video':
            presets = {
                'mp4': ConvertOptions(quality=23, preset='medium'),
                'avi': ConvertOptions(codec='libxvid'),
                'mkv': ConvertOptions(),
                'mov': ConvertOptions(quality=23),
                'wmv': ConvertOptions(),
                'webm': ConvertOptions(quality=28),
                'gif': ConvertOptions(width=480, fps=15, quality=10),
            }
            return presets.get(target_format, ConvertOptions())
        elif media_type == 'audio':
            audio_presets = {
                'mp3': ConvertOptions(audio_codec='libmp3lame', audio_bitrate='192k'),
                'wav': ConvertOptions(audio_codec='pcm_s16le'),
                'aac': ConvertOptions(audio_codec='aac', audio_bitrate='192k'),
                'flac': ConvertOptions(audio_codec='flac'),
                'ogg': ConvertOptions(audio_codec='libvorbis', audio_bitrate='192k'),
                'm4a': ConvertOptions(audio_codec='aac', audio_bitrate='192k'),
                'wma': ConvertOptions(audio_codec='wmav2', audio_bitrate='192k'),
            }
            return audio_presets.get(target_format, ConvertOptions(audio_bitrate='192k'))
        else:
            quality_map = {
                'jpg': 85, 'jpeg': 85, 'png': 85,
                'webp': 85, 'bmp': None, 'gif': None,
            }
            return ConvertOptions(quality=quality_map.get(target_format, 85))
