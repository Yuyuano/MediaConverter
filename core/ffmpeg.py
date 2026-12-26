import json
import os
import csv
import platform
import re
import shutil
import sys
import hashlib
import subprocess
import logging
import threading
from dataclasses import dataclass, replace
from pathlib import Path
from typing import List, Optional, Tuple

from . import platform_compat as pc
from .paths import history_dir

logger = logging.getLogger('MediaConverter')

_VERSION_RE = re.compile(r'ffmpeg version (\S+)')

# ── 硬件编码检测结论（原因码） ──
GPU_OK = 'ok'                                   # 硬件编码实测可用
GPU_NO_HARDWARE = 'no_hardware'                 # 没有硬件编码能力（无显卡 / 无驱动 / FFmpeg 无编码器）
GPU_ENCODER_MISSING = 'encoder_missing'         # 本机有显卡，但当前 FFmpeg 未编译对应编码器
GPU_DRIVER_TOO_OLD = 'driver_too_old'           # 驱动版本低于 FFmpeg 要求（NVENC 最常见）
GPU_DRIVER_MISSING = 'driver_missing'           # 驱动未安装 / 无法加载（nvcuda.dll 等）
GPU_RUNTIME_MISSING = 'runtime_missing'         # 硬件编码运行库缺失（amfrt64.dll / Intel MFX 等）
GPU_VERIFY_FAILED = 'verify_failed'             # 编码器存在但实测失败（显卡被占用、驱动异常等）

# 原因码 → 中文短标签（UI 展示用）
GPU_REASON_LABELS = {
    GPU_OK: '硬件编码可用',
    GPU_NO_HARDWARE: '未检测到硬件编码',
    GPU_ENCODER_MISSING: 'FFmpeg 缺少硬件编码器',
    GPU_DRIVER_TOO_OLD: '驱动版本过旧',
    GPU_DRIVER_MISSING: '驱动未安装',
    GPU_RUNTIME_MISSING: '编码运行库缺失',
    GPU_VERIFY_FAILED: '硬件编码实测失败',
}

# 厂商 → 展示名（保持旧版 `gpu_name` 文案不变，兼容既有 UI/测试）
_GPU_DISPLAY_NAMES = {
    'nvidia': 'NVIDIA (NVENC)',
    'amd': 'AMD (AMF)',
    'intel': 'Intel (QSV)',
    'apple': 'Apple (VideoToolbox)',
    'vaapi': 'VAAPI',
}
_GPU_VENDOR_LABELS = {
    'nvidia': 'NVIDIA',
    'amd': 'AMD',
    'intel': 'Intel',
    'apple': 'Apple',
    'vaapi': 'VAAPI',
}

# 各平台硬件编码候选：厂商 → (编码器列表, 硬件解码器/hwaccel)
#
# Windows：NVIDIA NVENC / AMD AMF / Intel QSV（沿用旧行为，一个字节都不变）；
# macOS：统一走 VideoToolbox（Apple Silicon 与 Intel Mac 的 AMD 独显都由系统
#         框架编码，不需要识别具体厂商）；
# Linux：NVIDIA NVENC（cuda 解码）+ VAAPI（AMD/Intel/开源驱动栈，vaapi）+
#         Intel QSV（oneVPL，qsv）。
_GPU_CANDIDATES_WINDOWS = (
    ('nvidia', ['h264_nvenc', 'hevc_nvenc', 'av1_nvenc'], 'cuda'),
    ('amd', ['h264_amf', 'hevc_amf', 'av1_amf'], 'd3d11va'),
    ('intel', ['h264_qsv', 'hevc_qsv', 'av1_qsv'], 'qsv'),
)
_GPU_CANDIDATES_MACOS = (
    ('apple', ['h264_videotoolbox', 'hevc_videotoolbox'], 'videotoolbox'),
)
_GPU_CANDIDATES_LINUX = (
    ('nvidia', ['h264_nvenc', 'hevc_nvenc', 'av1_nvenc'], 'cuda'),
    ('vaapi', ['h264_vaapi', 'hevc_vaapi', 'av1_vaapi'], 'vaapi'),
    ('intel', ['h264_qsv', 'hevc_qsv', 'av1_qsv'], 'qsv'),
)

# Windows 候选表的旧别名（保持既有导入方兼容；新代码请用 _gpu_candidates()）
_GPU_CANDIDATES = _GPU_CANDIDATES_WINDOWS


def _gpu_candidates() -> Tuple[Tuple[str, List[str], str], ...]:
    """按当前平台返回硬件编码候选表

    Returns:
        Tuple[Tuple[str, List[str], str], ...]: (厂商, 编码器列表, hwaccel) 序列
    """
    if pc.IS_MACOS:
        return _GPU_CANDIDATES_MACOS
    if pc.IS_LINUX:
        return _GPU_CANDIDATES_LINUX
    return _GPU_CANDIDATES_WINDOWS


def _hardware_vendor_order() -> Tuple[str, ...]:
    """硬件厂商探测优先级（macOS 以 Apple 集成显卡优先）"""
    if pc.IS_MACOS:
        return ('apple', 'amd', 'nvidia', 'intel')
    return ('nvidia', 'amd', 'intel')


def _hardware_encoder_family() -> str:
    """当前平台常见的硬件编码器家族名（用于「FFmpeg 缺少编码器」提示）"""
    if pc.IS_MACOS:
        return 'videotoolbox'
    if pc.IS_LINUX:
        return 'nvenc/vaapi/qsv'
    return 'nvenc/amf/qsv'


# 显卡名称厂商识别（WMI / nvidia-smi / lspci / system_profiler 返回值）
_VENDOR_PATTERNS = (
    ('apple', re.compile(r'\bapple\b', re.IGNORECASE)),
    ('nvidia', re.compile(r'nvidia|geforce|quadro|tesla|rtx\s|gtx\s|mx\d', re.IGNORECASE)),
    ('amd', re.compile(r'\bamd\b|\bradeon\b|advanced micro devices|\bati\b', re.IGNORECASE)),
    ('intel', re.compile(r'\bintel\b|arc\s|iris|uhd graphics', re.IGNORECASE)),
)

# 不适合作硬件编码主力的虚拟/基础显示适配器
_VIRTUAL_ADAPTER_RE = re.compile(
    r'microsoft basic display|microsoft remote display|virtual|parsec|'
    r'vmware|virtualbox|hyper-v|citrix|displaylink',
    re.IGNORECASE,
)

# Linux VAAPI 渲染节点（按常见顺序探测；不存在时说明没有可用 VA 设备）
_VAAPI_DEVICE_PATHS = (
    '/dev/dri/renderD128',
    '/dev/dri/renderD129',
    '/dev/dri/card0',
)


def vaapi_devices() -> List[str]:
    """当前系统可用的 VAAPI 渲染节点（供命令构建复用）

    转换命令若使用 VAAPI 编码器，需要 ``-vaapi_device <device>`` 与
    ``format=nv12,hwupload`` 滤镜；这里集中提供设备发现，避免各处重复写。

    Returns:
        List[str]: 存在的 ``/dev/dri/renderD*`` 路径；没有时返回空列表
    """
    return [path for path in _VAAPI_DEVICE_PATHS if Path(path).exists()]


def _vendor_of(name: str) -> Optional[str]:
    """按显卡名称判断厂商（识别不了返回 None）"""
    if not name:
        return None
    for vendor, pattern in _VENDOR_PATTERNS:
        if pattern.search(name):
            return vendor
    return None


@dataclass(frozen=True)
class GPUStatus:
    """显卡硬件与硬件编码能力检测结论（GUI / TUI 共用）"""

    hardware_type: Optional[str] = None     # 'nvidia' / 'amd' / 'intel' / 'apple' / 'vaapi' / None
    hardware_name: str = ''                 # 如 'NVIDIA GeForce RTX 4060'（识别不到时为空）
    driver_version: str = ''                # 如 '566.36'（识别不到时为空；macOS 为系统版本）
    required_version: str = ''              # 驱动过旧时 FFmpeg 要求的最低驱动版本，如 '610.00'
    encoder: Optional[str] = None           # 可用时的硬件编码器，如 'h264_nvenc'
    hwaccel: Optional[str] = None           # 对应硬件解码器，如 'cuda' / 'videotoolbox'
    usable: bool = False                    # 硬件编码是否真的可用
    reason: str = GPU_NO_HARDWARE           # 原因码，见 GPU_* 常量
    message: str = ''                       # 一行中文结论（GUI 直接展示）
    advice: str = ''                        # 多行中文可执行建议，'\n' 分隔
    detail: str = ''                        # FFmpeg 原始错误前几行（排障用）

    def as_dict(self) -> dict:
        """转成普通字典（TUI / 序列化场景使用，键名与字段一致）"""
        return {
            'hardware_type': self.hardware_type,
            'hardware_name': self.hardware_name,
            'driver_version': self.driver_version,
            'required_version': self.required_version,
            'encoder': self.encoder,
            'hwaccel': self.hwaccel,
            'usable': self.usable,
            'reason': self.reason,
            'message': self.message,
            'advice': self.advice,
            'detail': self.detail,
        }

    @property
    def hardware_detected(self) -> bool:
        """是否识别到物理显卡（不代表编码可用）"""
        return bool(self.hardware_type)

    @property
    def vendor_label(self) -> str:
        """厂商展示名（'NVIDIA' / 'AMD' / 'Intel' / 'Apple'）"""
        return _GPU_VENDOR_LABELS.get(str(self.hardware_type or '').lower(), '')

    @property
    def display_name(self) -> str:
        """界面展示名：优先真实显卡型号，其次厂商标签"""
        if self.hardware_name:
            return self.hardware_name
        if self.encoder and self.hardware_type:
            return _GPU_DISPLAY_NAMES.get(self.hardware_type, self.hardware_type.upper())
        return self.vendor_label


def _default_status(message: str = '尚未检测显卡硬件编码') -> GPUStatus:
    """未检测 / 检测失败时的默认结论"""
    return GPUStatus(reason=GPU_NO_HARDWARE, message=message)


# 跨实例共享的 GPU 检测结果缓存（键 = ffmpeg 路径 + 文件指纹），
# 避免每个 MediaConverter 实例 / 每个页面第一次转换都重复实测编码。
_GPU_DETECT_CACHE: dict = {}
#: 保护 _GPU_DETECT_CACHE 的读写与「检测 + 回填」过程（并发 init() 不重复实测）
_GPU_CACHE_LOCK = threading.Lock()


def _gpu_cache_key(ffmpeg_path: Optional[str]):
    if not ffmpeg_path:
        return None
    try:
        st = os.stat(ffmpeg_path)
        return (ffmpeg_path, st.st_mtime_ns, st.st_size)
    except OSError:
        return (ffmpeg_path,)


def clear_gpu_cache():
    """清空共享 GPU 检测缓存（测试用）。"""
    with _GPU_CACHE_LOCK:
        _GPU_DETECT_CACHE.clear()


def _parse_wmic_csv(text: str) -> List[Tuple[str, str]]:
    """解析 ``wmic ... /format:csv`` 兜底输出为 (型号, 驱动版本) 列表。

    wmic 的 CSV 可能带表头（``Node,DriverVersion,Name``）且型号字段可能被引号
    包裹并含逗号；直接 ``line.split(',')`` 会把含逗号的型号切错位。这里用
    ``csv`` 模块按表头定位列，无表头时退回最后两列。
    """
    lines = [line for line in (text or '').splitlines() if line.strip()]
    if not lines:
        return []
    try:
        rows = list(csv.reader(lines))
    except csv.Error:
        return []
    if not rows:
        return []
    header = [cell.strip().lower() for cell in rows[0]]
    name_index = next(
        (index for index, cell in enumerate(header) if cell == 'name'), None)
    driver_index = next(
        (index for index, cell in enumerate(header) if cell == 'driverversion'), None)
    adapters: List[Tuple[str, str]] = []
    if name_index is not None and driver_index is not None:
        data_rows = rows[1:]
        for row in data_rows:
            if len(row) <= max(name_index, driver_index):
                continue
            name = row[name_index].strip()
            driver = row[driver_index].strip()
            if name and not _VIRTUAL_ADAPTER_RE.search(name):
                adapters.append((name, driver))
        return adapters
    # 无表头（极旧 / 精简 wmic）：保留最后两列兜底
    for row in rows:
        if len(row) < 3:
            continue
        name = row[-2].strip()
        driver = row[-1].strip()
        if name and not _VIRTUAL_ADAPTER_RE.search(name):
            adapters.append((name, driver))
    return adapters


class FFmpegManager:
    """FFmpeg 路径查找与 GPU 检测"""

    def __init__(self):
        if getattr(sys, 'frozen', False):
            meipass = getattr(sys, '_MEIPASS', None)
            self.base_dir = (Path(meipass) if meipass
                             else Path(sys.executable).parent)
            self.app_dir = Path(sys.executable).parent
        else:
            self.base_dir = Path(__file__).parent.parent
            self.app_dir = self.base_dir
        self.ffmpeg_path: Optional[str] = None
        self.ffprobe_path: Optional[str] = None
        self.gpu_type: Optional[str] = None
        self._hwaccel: Optional[str] = None
        self._gpu_status: GPUStatus = _default_status()
        #: 最近一次指纹校验发现的变更告警（空串 = 一致 / 尚未校验）；由
        #: MediaConverter.init() 转成 UI 可读的 warning 日志行。
        self.ffmpeg_hash_warning: str = ''
        #: 滤镜列表缓存（键为 ffmpeg 路径，值为滤镜名集合）；供 libplacebo
        #: 等可选滤镜的可用性判断使用，避免每次导出都重跑 -filters。
        self._filter_cache: dict = {}
        self._filter_lock = threading.Lock()

    # ── 路径查找 ──

    def find_ffmpeg(self) -> Optional[str]:
        """按「env → 本机安装 → 打包内置」的顺序查找可用的 ffmpeg

        本机优先、内置兜底：用户自己装过 FFmpeg 时用本机的（通常更新），
        没有时回退到随包分发的版本。

        Returns:
            Optional[str]: 已验证可用的 ffmpeg 路径；找不到返回 None
        """
        if self.ffmpeg_path and Path(self.ffmpeg_path).exists():
            return self.ffmpeg_path

        # 延迟导入：ffmpeg_setup 只依赖 paths，不反向依赖本模块，避免潜在环
        from .ffmpeg_setup import candidate_paths

        for candidate in candidate_paths():
            if Path(candidate).exists() and self._verify(candidate):
                self.ffmpeg_path = str(candidate)
                logger.info(f"使用 FFmpeg: {self.ffmpeg_path}")
                self._find_ffprobe()
                self._verify_ffmpeg_hash()
                return self.ffmpeg_path

        # 兜底：PATH 中的 ffmpeg（candidate_paths 已含 shutil.which，这里保留
        # 旧行为以兼容个别 PATH 特殊情况；POSIX 上没有 where 命令）
        try:
            found = shutil.which('ffmpeg')
            if found and self._verify(found):
                self.ffmpeg_path = found
                self._find_ffprobe()
                self._verify_ffmpeg_hash()
                return self.ffmpeg_path
        except (OSError, subprocess.SubprocessError):
            pass
        return None

    def _verify_ffmpeg_hash(self):
        """把 FFmpeg 二进制指纹记录到 history/（程序目录可能只读）

        Linux/macOS 上程序可能安装在 ``/usr``、``/opt``、``/Applications`` 等
        只读前缀，不能往程序目录写文件；``history/`` 始终是运行期可写的。

        指纹与首次记录不一致时除了写日志，还把完整告警保存在
        :attr:`ffmpeg_hash_warning`，由 ``MediaConverter.init()`` 转发到 UI
        日志面板（核心层不直接弹窗，但不能静默）。
        """
        if not self.ffmpeg_path:
            return
        try:
            hash_dir = history_dir()
            hash_dir.mkdir(parents=True, exist_ok=True)
            hash_file = hash_dir / "ffmpeg.sha256"
            if not hash_file.exists():
                hash_file.write_text(self._file_sha256(self.ffmpeg_path), encoding='utf-8')
                self.ffmpeg_hash_warning = ''
                return
            try:
                st = os.stat(self.ffmpeg_path)
                fast_fingerprint = f"{st.st_mtime_ns}-{st.st_size}"
            except OSError:
                fast_fingerprint = None
            lines = hash_file.read_text(encoding='utf-8').strip().splitlines()
            stored_hash = lines[0] if lines else ''
            if fast_fingerprint is not None and len(lines) == 2 and lines[1] == fast_fingerprint:
                self.ffmpeg_hash_warning = ''
                return
            current_hash = self._file_sha256(self.ffmpeg_path)
            if stored_hash != current_hash:
                warning = (
                    "FFmpeg 二进制指纹与历史记录不一致（文件可能已被替换或更新）\n"
                    f"  文件: {self.ffmpeg_path}\n"
                    f"  历史 SHA256: {stored_hash or '(空)'}\n"
                    f"  当前 SHA256: {current_hash}\n"
                    "  如果这不是你本人更新过 FFmpeg，请立即检查该文件来源是否可信"
                    "（可能被替换为恶意程序）。"
                )
                self.ffmpeg_hash_warning = warning
                logger.warning(warning)
            else:
                self.ffmpeg_hash_warning = ''
            if fast_fingerprint is not None:
                hash_file.write_text(f"{current_hash}\n{fast_fingerprint}", encoding='utf-8')
        except (OSError, UnicodeDecodeError) as e:
            # 历史指纹文件损坏（非法 UTF-8 字节 / 磁盘错误）不能让 init() 崩溃：
            # UnicodeDecodeError 不是 OSError，必须显式捕获，否则安装完 FFmpeg
            # 立即调用 init() 时会直接抛到 UI 层。
            logger.debug(f"FFmpeg 哈希校验失败: {e}")

    def _file_sha256(self, filepath: str) -> str:
        h = hashlib.sha256()
        with open(filepath, 'rb') as f:
            for chunk in iter(lambda: f.read(65536), b''):
                h.update(chunk)
        return h.hexdigest()

    def _find_ffprobe(self):
        if not self.ffmpeg_path:
            return
        base = Path(self.ffmpeg_path).parent
        probe = base / pc.FFPROBE_EXE
        if probe.exists():
            if self._verify_ffprobe(str(probe)):
                self.ffprobe_path = str(probe)
                return
        # PATH 搜索（shutil.which 在 Windows / POSIX 都可用，不依赖 where 命令）
        found = shutil.which('ffprobe')
        if found and self._verify_ffprobe(found):
            self.ffprobe_path = found
            return
        self.ffprobe_path = None

    def _verify_ffprobe(self, path: str) -> bool:
        try:
            r = subprocess.run(
                [path, '-version'], stdin=subprocess.DEVNULL, capture_output=True,
                text=True, encoding='utf-8', errors='replace',
                timeout=5, **pc.no_window_kwargs()
            )
            return r.returncode == 0 and 'version' in r.stdout
        except (OSError, subprocess.SubprocessError):
            return False

    def _verify(self, path: str) -> bool:
        try:
            r = subprocess.run(
                [path, '-version'], stdin=subprocess.DEVNULL, capture_output=True,
                text=True, encoding='utf-8', errors='replace',
                timeout=5, **pc.no_window_kwargs()
            )
            return r.returncode == 0 and 'version' in r.stdout
        except (OSError, subprocess.SubprocessError):
            return False

    def get_version(self) -> str:
        if not self.ffmpeg_path:
            return ""
        try:
            r = subprocess.run(
                [self.ffmpeg_path, '-version'], stdin=subprocess.DEVNULL,
                capture_output=True, text=True,
                encoding='utf-8', errors='replace',
                timeout=5, **pc.no_window_kwargs()
            )
            m = _VERSION_RE.search(r.stdout)
            return m.group(1) if m else 'unknown'
        except (OSError, subprocess.SubprocessError):
            return 'unknown'

    # ── GPU 检测 ──

    def detect_gpu(self) -> Tuple[Optional[str], Optional[str]]:
        """检测硬件编码能力，返回 (gpu_type, hwaccel)；不可用时均为 None

        检测结论（含"有显卡但不可用"的确切原因）保存在 :attr:`gpu_status`，
        供 UI 展示可执行的修复建议。结果按 ffmpeg 文件指纹缓存。
        """
        if not self.ffmpeg_path:
            self.gpu_type, self._hwaccel = None, None
            self._gpu_status = _default_status('未找到 FFmpeg，无法检测显卡硬件编码')
            return None, None

        cache_key = _gpu_cache_key(self.ffmpeg_path)
        # 锁内完成「查缓存 → 检测 → 回填」：并发 init() 不会重复实测，
        # 也不会在 OrderedDict / dict 上竞态写。
        with _GPU_CACHE_LOCK:
            cached = _GPU_DETECT_CACHE.get(cache_key)
            if cached is not None:
                self._apply_status(cached)
                return self.gpu_type, self._hwaccel

            status = self._detect_gpu_status()
            self._apply_status(status)
            if cache_key is not None:
                _GPU_DETECT_CACHE[cache_key] = status
            return self.gpu_type, self._hwaccel

    def _apply_status(self, status: GPUStatus) -> None:
        """把检测结论同步到旧版 gpu_type / hwaccel 字段（仅可用时非空）"""
        self._gpu_status = status
        self.gpu_type = status.hardware_type if status.usable else None
        self._hwaccel = status.hwaccel if status.usable else None

    @property
    def gpu_status(self) -> GPUStatus:
        """最近一次 GPU 检测结论"""
        return self._gpu_status

    def _detect_gpu_status(self) -> GPUStatus:
        """完整检测流程：编码器列表 → 逐个实测 → 归类失败原因 → 探测真实显卡

        结论分三种：

        1. 某个硬件编码器实测通过 → 可用；
        2. 本机确实有显卡，但驱动/运行库/编码器缺失 → 明确告知原因与修复方法；
        3. 本机没有可用显卡 → 正常回退 CPU（INFO 级别，不吓用户）。
        """
        encoders_output = self._list_encoders()
        failures: dict = {}
        for gpu_type, encoders, hwaccel in _gpu_candidates():
            encoder = next((e for e in encoders if e in encoders_output), None)
            if not encoder:
                continue
            ok, detail = self._verify_gpu_encoder_detail(encoder)
            if ok:
                name, driver = self._probe_hardware_for(gpu_type)
                label = name or _GPU_VENDOR_LABELS.get(gpu_type, gpu_type.upper())
                status = GPUStatus(
                    hardware_type=gpu_type,
                    hardware_name=name,
                    driver_version=driver,
                    encoder=encoder,
                    hwaccel=hwaccel,
                    usable=True,
                    reason=GPU_OK,
                    message=f'GPU 硬件编码可用: {label}',
                )
                logger.info(f"GPU 硬件编码可用: {label} ({encoder})")
                return status
            failures[gpu_type] = (encoder, detail)

        hw_type, hw_name, hw_driver = self._probe_gpu_hardware()

        # 情况 A：本机没有可用显卡（或探测不到）→ 正常回退 CPU
        if hw_type is None:
            for gpu_type, (encoder, detail) in failures.items():
                reason, required = self._classify_gpu_failure(encoder, detail)
                if reason == GPU_DRIVER_TOO_OLD:
                    # FFmpeg 明确说"驱动版本过旧"→ 卡和驱动都在，只是版本不够
                    status = GPUStatus(
                        hardware_type=gpu_type,
                        driver_version=hw_driver,
                        required_version=required,
                        reason=reason,
                        detail=detail,
                        message=self._build_message(
                            reason, _GPU_VENDOR_LABELS.get(gpu_type, gpu_type.upper()),
                            _GPU_VENDOR_LABELS.get(gpu_type, gpu_type.upper()), required),
                    )
                    status = replace(status, advice=self._build_advice(
                        status, status.display_name, status.vendor_label))
                    logger.warning(f"{status.message}\n{status.advice}")
                    return status
            detail = next(iter(failures.values()))[1] if failures else ''
            status = GPUStatus(
                reason=GPU_NO_HARDWARE,
                message='未检测到可用的显卡硬件编码，使用 CPU 软件编码',
                detail=detail,
            )
            logger.info(status.message)
            return status

        # 把「真实硬件厂商」映射到「候选编码器厂商」
        # （macOS 无论芯片厂商都走 VideoToolbox；Linux 的 AMD/Intel 走 VAAPI）
        candidate_type = self._match_candidate_type(hw_type, failures)

        # 情况 B：识别到显卡，但没有与之匹配的硬件编码器
        if candidate_type is None:
            label = hw_name or _GPU_VENDOR_LABELS.get(hw_type, hw_type.upper())
            status = GPUStatus(
                hardware_type=hw_type,
                hardware_name=hw_name,
                driver_version=hw_driver,
                reason=GPU_ENCODER_MISSING,
                message=f'检测到 {label} 显卡，但当前 FFmpeg 未包含对应的硬件编码器',
            )
            status = replace(status, advice=self._build_advice(
                status, status.display_name, status.vendor_label))
            logger.warning(f"{status.message}\n{status.advice}")
            return status

        # 情况 C：有硬件编码器但实测失败 → 归类原因（用与真实硬件匹配的那条）
        gpu_type = candidate_type
        encoder, detail = failures[gpu_type]
        reason, required = self._classify_gpu_failure(encoder, detail)
        vendor = _GPU_VENDOR_LABELS.get(gpu_type, gpu_type.upper())
        display = hw_name or vendor
        status = GPUStatus(
            hardware_type=gpu_type,
            hardware_name=hw_name,
            driver_version=hw_driver,
            required_version=required,
            reason=reason,
            detail=detail,
            usable=False,
            message=self._build_message(reason, display, vendor, required),
        )
        status = replace(status, advice=self._build_advice(status, display, vendor))
        # 有显卡但不可用属于"可修复问题"，用 WARNING 让用户能在日志里看到
        logger.warning(f"{status.message}\n{status.advice}")
        return status

    @staticmethod
    def _match_candidate_type(hardware_type: Optional[str], failures: dict) -> Optional[str]:
        """把探测到的真实硬件厂商映射到候选编码器厂商

        - Windows：厂商一一对应（NVIDIA/AMD/Intel）；
        - macOS：任何芯片（Apple Silicon 或 Intel Mac 的 AMD 独显）都由
          VideoToolbox 编码 → 映射到 ``apple``；
        - Linux：NVIDIA 走 NVENC，AMD/Intel 走 VAAPI（Intel 若同时有 QSV 候选，
          优先与硬件同名的 ``intel``）。

        Args:
            hardware_type: 探测到的硬件厂商（可能为 None）
            failures: 已实测失败的候选（键为候选厂商）

        Returns:
            Optional[str]: 匹配到的候选厂商；没有可匹配项时返回 None
        """
        if not hardware_type:
            return None
        if hardware_type in failures:
            return hardware_type
        if pc.IS_MACOS:
            return 'apple' if 'apple' in failures else None
        if pc.IS_LINUX:
            if hardware_type == 'intel' and 'intel' in failures:
                return 'intel'
            if hardware_type in ('amd', 'intel') and 'vaapi' in failures:
                return 'vaapi'
        return None

    def _list_encoders(self) -> str:
        """读取 ffmpeg -encoders 输出（失败返回空串）"""
        if not self.ffmpeg_path:
            return ''
        try:
            r = subprocess.run(
                [self.ffmpeg_path, '-encoders'], stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True, encoding='utf-8', errors='replace',
                timeout=10, **pc.no_window_kwargs()
            )
            return r.stdout or ''
        except (OSError, subprocess.SubprocessError):
            return ''

    @staticmethod
    def _parse_filter_names(text: str) -> set:
        """从 ``ffmpeg -filters`` 输出解析滤镜名集合（忽略表头 / 说明行）"""
        names = set()
        for line in str(text or '').splitlines():
            parts = line.split()
            if len(parts) < 4:
                continue
            flags, name, io = parts[0], parts[1], parts[2]
            if (len(flags) in (2, 3) and '->' in io
                    and set(flags) <= set('.TSC|')):
                names.add(name)
        return names

    def _list_filters(self) -> set:
        """读取并缓存当前 FFmpeg 的滤镜名集合（失败返回空集合）"""
        path = self.ffmpeg_path
        if not path:
            return set()
        with self._filter_lock:
            cached = self._filter_cache.get(path)
            if cached is not None:
                return set(cached)
        try:
            r = subprocess.run(
                [path, '-hide_banner', '-filters'], stdin=subprocess.DEVNULL,
                capture_output=True, text=True, encoding='utf-8',
                errors='replace', timeout=10, **pc.no_window_kwargs())
        except (OSError, subprocess.SubprocessError):
            return set()
        if r.returncode != 0:
            return set()
        names = self._parse_filter_names(r.stdout or '')
        if names:
            with self._filter_lock:
                self._filter_cache[path] = set(names)
        return names

    def has_filter(self, name: str) -> bool:
        """当前 FFmpeg 是否包含指定滤镜（如 ``libplacebo``）"""
        wanted = str(name or '').strip()
        if not wanted or not self.ffmpeg_path:
            return False
        return wanted in self._list_filters()

    @staticmethod
    def _build_message(reason: str, display: str, vendor: str, required: str) -> str:
        """按原因码生成一行中文结论"""
        if reason == GPU_DRIVER_TOO_OLD:
            need = f'（需要 {required} 或更新版本）' if required else ''
            return f'检测到 {display}，但显卡驱动版本过旧{need}，硬件编码不可用'
        if reason == GPU_DRIVER_MISSING:
            return f'检测到 {display}，但{vendor} 驱动未安装或无法加载，硬件编码不可用'
        if reason == GPU_RUNTIME_MISSING:
            return f'检测到 {display}，但{vendor} 硬件编码运行库缺失/驱动异常，硬件编码不可用'
        if reason == GPU_ENCODER_MISSING:
            return f'检测到 {display} 显卡，但当前 FFmpeg 未包含对应的硬件编码器'
        return f'检测到 {display}，但硬件编码实测失败，已改用 CPU 编码'

    @staticmethod
    def _build_advice(status: GPUStatus, display: str, vendor: str) -> str:
        """按原因码生成可执行的中文建议（多行，按平台给不同操作）"""
        reason = status.reason
        driver = status.driver_version
        driver_text = f'（当前驱动 {driver}）' if driver else ''
        ffmpeg_name = pc.FFMPEG_EXE
        if reason == GPU_DRIVER_TOO_OLD:
            req = status.required_version or '最新版本'
            lines = [
                f'当前 FFmpeg 的 {vendor} 硬件编码需要驱动 {req} 或更新版本，'
                f'本机显卡驱动过旧{driver_text}。',
            ]
            if pc.IS_MACOS:
                lines.append('请更新 macOS 到最新版本后重启本程序（显卡驱动随系统版本发布）。')
            elif pc.IS_LINUX:
                lines.append('请更新 NVIDIA 官方显卡驱动后重启本程序。')
            else:
                lines.append('解决办法一：到显卡厂商官网更新显卡驱动（推荐），更新后重启本程序。')
            lines.append(
                '解决办法二：改用 7.x 及更早版本的 FFmpeg（其硬件编码兼容旧驱动），'
                f'把 FFMPEG_PATH 环境变量指向该 {ffmpeg_name} 后重启程序。')
            lines.append('在修复前程序会自动使用 CPU 编码，转换仍可正常完成（只是较慢）。')
        elif reason == GPU_DRIVER_MISSING:
            lines = [
                f'本机识别到 {display}，但 {vendor} 驱动未安装或加载失败{driver_text}。',
            ]
            if pc.IS_MACOS:
                lines.append('请更新 macOS 到最新版本后重启本程序；修复前将使用 CPU 编码。')
            elif pc.IS_LINUX:
                lines.append(
                    '请安装/更新显卡驱动（NVIDIA 官方驱动或 Mesa）后重启本程序；'
                    '修复前将使用 CPU 编码。')
            else:
                lines.append('请安装/重装显卡驱动后重启本程序；修复前将使用 CPU 编码。')
        elif reason == GPU_RUNTIME_MISSING:
            lines = [
                f'本机识别到 {display}，但硬件编码运行库缺失或驱动异常{driver_text}。',
            ]
            if pc.IS_MACOS:
                lines.append('请更新 macOS 到最新版本后重启本程序；修复前将使用 CPU 编码。')
            elif pc.IS_LINUX:
                lines.append(
                    '请安装/更新 VAAPI 运行库（libva、intel-media-va-driver 或 '
                    'mesa-va-drivers）与显卡驱动后重启本程序；修复前将使用 CPU 编码。')
            else:
                lines.append(
                    '请更新显卡驱动（AMD Adrenalin / Intel 显卡驱动）后重启本程序；'
                    '修复前将使用 CPU 编码。')
        elif reason == GPU_ENCODER_MISSING:
            lines = [
                f'本机识别到 {display}，但当前 FFmpeg 未编译对应的硬件编码器。',
                f'请换用包含 {_hardware_encoder_family()} 的 FFmpeg 构建，'
                '或设置 FFMPEG_PATH 指向本机 FFmpeg；修复前将使用 CPU 编码。',
            ]
        else:
            lines = [
                f'本机识别到 {display}，但硬件编码实测失败{driver_text}。',
            ]
            if pc.IS_MACOS:
                lines.append('请更新 macOS 到最新版本后重启程序；'
                             '若仍然失败，可关闭 GPU 加速改用 CPU 编码。')
            else:
                lines.append('请更新显卡驱动后重启程序；'
                             '若仍然失败，可关闭 GPU 加速改用 CPU 编码。')
        if status.detail:
            first = status.detail.strip().splitlines()
            if first:
                lines.append(f'FFmpeg 原始错误: {first[0]}')
        return '\n'.join(lines)

    @staticmethod
    def _classify_gpu_failure(encoder: str, detail: str) -> Tuple[str, str]:
        """把 FFmpeg 实测失败输出归类成原因码，并提取要求的最低驱动版本

        关键词覆盖 Windows（NVENC / AMF / QSV）与 POSIX
        （VAAPI / libva / VideoToolbox），无法归类时返回实测失败。

        Returns:
            Tuple[str, str]: (原因码, 要求的最低驱动版本或空串)
        """
        text = detail or ''
        low = text.lower()
        encoder_low = (encoder or '').lower()
        required = ''
        m = re.search(r'minimum required nvidia driver for nvenc is\s*([\d.]+)', text, re.IGNORECASE)
        if m:
            required = m.group(1).rstrip('.')
        if 'nvenc api version' in low or required or 'minimum required nvidia driver' in low:
            return GPU_DRIVER_TOO_OLD, required
        if 'nvcuda' in low or 'cannot load nvcuda' in low or 'libcuda' in low:
            return GPU_DRIVER_MISSING, ''
        if 'amfrt64' in low or ('amf' in encoder_low and 'dll' in low):
            return GPU_RUNTIME_MISSING, ''
        if 'mfx' in low or 'libvpl' in low or 'qsv' in encoder_low:
            return GPU_RUNTIME_MISSING, ''
        # Linux VAAPI：libva 运行库缺失 / 没有 VA 设备 / 驱动不支持硬件编码
        if ('vaapi' in encoder_low or 'vaapi' in low or 'libva' in low
                or 'va display' in low or 'vainitialize' in low):
            return GPU_RUNTIME_MISSING, ''
        # macOS VideoToolbox：系统框架无法创建编码会话（系统版本/驱动状态异常）
        if ('videotoolbox' in encoder_low or 'videotoolbox' in low
                or 'vtcompressionsession' in low):
            return GPU_VERIFY_FAILED, ''
        return GPU_VERIFY_FAILED, ''

    # ── 硬件探测（nvidia-smi / WMI / system_profiler / lspci） ──

    def _probe_gpu_hardware(self) -> Tuple[Optional[str], str, str]:
        """探测本机真实显卡（即使驱动过旧也能识别型号）

        Windows 用 WMI（PowerShell/CIM + wmic 兜底）；Linux 用 nvidia-smi +
        lspci；macOS 用 ``system_profiler``。任何探测失败都只返回空结构。

        Returns:
            Tuple[Optional[str], str, str]: (厂商, 显卡型号, 驱动版本)
        """
        name, driver = self._probe_nvidia_smi()
        if name:
            return 'nvidia', name, driver
        adapters = self._probe_adapters()
        for vendor in _hardware_vendor_order():
            for adapter_name, adapter_driver in adapters:
                if _vendor_of(adapter_name) == vendor:
                    if pc.IS_MACOS:
                        # macOS 无论芯片厂商都由 VideoToolbox 编码
                        return 'apple', adapter_name, adapter_driver
                    return vendor, adapter_name, adapter_driver
        return None, '', ''

    def _probe_hardware_for(self, vendor: str) -> Tuple[str, str]:
        """探测指定厂商的真实显卡型号与驱动版本（识别不到返回空串）"""
        if vendor == 'nvidia':
            name, driver = self._probe_nvidia_smi()
            if name:
                return name, driver
        adapters = self._probe_adapters()
        if vendor == 'apple':
            # macOS：任意一块真实显示芯片都足以说明 VideoToolbox 的硬件来源
            for adapter_name, adapter_driver in adapters:
                return adapter_name, adapter_driver
            return '', ''
        if vendor == 'vaapi':
            # VAAPI 不限定厂商：AMD / Intel 都可以，取第一块非虚拟显示适配器
            for adapter_name, adapter_driver in adapters:
                if _vendor_of(adapter_name) in ('amd', 'intel'):
                    return adapter_name, adapter_driver
            for adapter_name, adapter_driver in adapters:
                return adapter_name, adapter_driver
            return '', ''
        for adapter_name, adapter_driver in adapters:
            if _vendor_of(adapter_name) == vendor:
                return adapter_name, adapter_driver
        return '', ''

    def _probe_adapters(self) -> List[Tuple[str, str]]:
        """按平台枚举显示适配器（型号, 驱动版本）；探测失败返回空列表"""
        if pc.IS_MACOS:
            return self._probe_macos_adapters()
        if pc.IS_LINUX:
            return self._probe_lspci_adapters()
        return self._probe_wmi_adapters()

    def _probe_nvidia_smi(self) -> Tuple[str, str]:
        """通过 nvidia-smi 读取显卡型号与驱动版本（不可用时返回空串）"""
        exe = shutil.which('nvidia-smi')
        if not exe and pc.IS_WINDOWS:
            exe = shutil.which('nvidia-smi.exe')
        if not exe:
            if pc.IS_WINDOWS:
                candidates = [
                    Path(os.environ.get('SystemRoot', 'C:/Windows')) / 'System32' / 'nvidia-smi.exe',
                    Path(os.environ.get('ProgramFiles', 'C:/Program Files'))
                    / 'NVIDIA Corporation' / 'NVSMI' / 'nvidia-smi.exe',
                ]
            else:
                # Linux 常见位置（nvidia 驱动包 / 容器内）；macOS 没有 nvidia-smi
                candidates = [
                    Path('/usr/bin/nvidia-smi'),
                    Path('/usr/local/bin/nvidia-smi'),
                    Path('/usr/local/nvidia/bin/nvidia-smi'),
                ]
            exe = next((str(p) for p in candidates if p.exists()), None)
        if not exe:
            return '', ''
        try:
            r = subprocess.run(
                [exe, '--query-gpu=name,driver_version', '--format=csv,noheader'],
                stdin=subprocess.DEVNULL, capture_output=True, text=True,
                encoding='utf-8', errors='replace',
                timeout=8, **pc.no_window_kwargs()
            )
            if r.returncode != 0:
                logger.debug(f"nvidia-smi 不可用: {(r.stderr or '').strip()[:200]}")
                return '', ''
            for line in (r.stdout or '').splitlines():
                line = line.strip()
                if not line:
                    continue
                parts = [p.strip() for p in line.split(',')]
                if len(parts) < 2 or not re.match(r'^\d', parts[-1]):
                    # 格式不符（不是 nvidia-smi 的 csv 输出）→ 视为识别失败
                    continue
                # 型号里若含逗号，驱动版本固定是最后一列，其余都归型号
                return ', '.join(parts[:-1]), parts[-1]
        except (OSError, subprocess.SubprocessError):
            return '', ''
        return '', ''

    def _probe_wmi_adapters(self) -> List[Tuple[str, str]]:
        """通过 WMI 枚举显示适配器（型号, 驱动版本），跳过虚拟显卡

        仅 Windows 有效；PowerShell/CIM 都不可用时返回空列表。
        """
        if not pc.IS_WINDOWS:
            return []
        raw = self._run_powershell(
            'Get-CimInstance Win32_VideoController | '
            'Select-Object Name,DriverVersion | ConvertTo-Json -Compress'
        )
        if not raw:
            raw = self._run_wmic()
        adapters: List[Tuple[str, str]] = []
        if not raw:
            return adapters
        text = raw.strip()
        try:
            data = json.loads(text)
        except ValueError:
            data = None
        if data is not None:
            items = [data] if isinstance(data, dict) else data
            if isinstance(items, list):
                for item in items:
                    if not isinstance(item, dict):
                        continue
                    name = str(item.get('Name') or '').strip()
                    driver = str(item.get('DriverVersion') or '').strip()
                    if name and not _VIRTUAL_ADAPTER_RE.search(name):
                        adapters.append((name, driver))
            return adapters
        # 非 JSON（wmic 输出）按 CSV 兜底解析：型号含逗号时不能直接 split(',')
        return _parse_wmic_csv(text)

    def _probe_macos_adapters(self) -> List[Tuple[str, str]]:
        """macOS：用 ``system_profiler SPDisplaysDataType -json`` 解析显示芯片

        macOS 的显卡驱动随系统版本发布，没有独立的驱动版本号，因此
        ``driver_version`` 用系统版本（如 ``14.5``）代替。

        Returns:
            List[Tuple[str, str]]: (芯片型号, 驱动/系统版本)；失败返回空列表
        """
        exe = shutil.which('system_profiler')
        if not exe and Path('/usr/sbin/system_profiler').exists():
            # GUI 进程的 PATH 可能不含 /usr/sbin
            exe = '/usr/sbin/system_profiler'
        if not exe:
            return []
        try:
            r = subprocess.run(
                [exe, 'SPDisplaysDataType', '-json'],
                stdin=subprocess.DEVNULL, capture_output=True, text=True,
                encoding='utf-8', errors='replace',
                timeout=15, **pc.no_window_kwargs()
            )
        except (OSError, subprocess.SubprocessError):
            return []
        if r.returncode != 0 or not r.stdout:
            logger.debug(f"system_profiler 探测显卡失败: {(r.stderr or '').strip()[:200]}")
            return []
        try:
            data = json.loads(r.stdout)
        except ValueError:
            return []
        items = data.get('SPDisplaysDataType') if isinstance(data, dict) else None
        if isinstance(items, dict):
            items = [items]
        if not isinstance(items, list):
            return []
        try:
            system_version = platform.mac_ver()[0]
        except (OSError, ValueError):
            system_version = ''
        adapters: List[Tuple[str, str]] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            name = ''
            for key in ('sppci_model', 'spdisplays_chipset_model', '_name', 'spdisplays_vendor'):
                value = item.get(key)
                if isinstance(value, str) and value.strip():
                    name = value.strip()
                    break
            driver = ''
            for key in ('spdisplays_driver_version', 'sppci_driver_version', 'spdisplays_driver'):
                value = item.get(key)
                if isinstance(value, str) and value.strip():
                    driver = value.strip()
                    break
            driver = driver or system_version
            if name and not _VIRTUAL_ADAPTER_RE.search(name):
                adapters.append((name, driver))
        return adapters

    def _probe_lspci_adapters(self) -> List[Tuple[str, str]]:
        """Linux：用 ``lspci -nn`` 枚举显示控制器（型号, 空驱动版本）

        驱动版本只有 NVIDIA 能通过 nvidia-smi 拿到，其它厂商留空。

        Returns:
            List[Tuple[str, str]]: (型号, '')；没有 lspci 时返回空列表
        """
        exe = shutil.which('lspci')
        if not exe and Path('/usr/bin/lspci').exists():
            exe = '/usr/bin/lspci'
        if not exe:
            return []
        try:
            r = subprocess.run(
                [exe, '-nn'],
                stdin=subprocess.DEVNULL, capture_output=True, text=True,
                encoding='utf-8', errors='replace',
                timeout=10, **pc.no_window_kwargs()
            )
        except (OSError, subprocess.SubprocessError):
            return []
        if r.returncode != 0:
            logger.debug(f"lspci 探测显卡失败: {(r.stderr or '').strip()[:200]}")
            return []
        adapters: List[Tuple[str, str]] = []
        display_kinds = ('vga compatible controller', '3d controller', 'display controller')
        for line in (r.stdout or '').splitlines():
            low = line.lower()
            if not any(kind in low for kind in display_kinds):
                # 跳过 USB / 音频等其它 PCI 控制器
                continue
            match = re.search(
                r'controller\s*(?:\[[0-9a-f]{4}\])?\s*:\s*(.+)$', line, re.IGNORECASE)
            if not match:
                continue
            name = re.sub(r'\s*\[[0-9a-f]{4}:[0-9a-f]{4}\]', '',
                          match.group(1), flags=re.IGNORECASE)
            name = re.sub(r'\s*\(rev [0-9a-f]+\)\s*$', '', name, flags=re.IGNORECASE)
            name = name.strip()
            if name and not _VIRTUAL_ADAPTER_RE.search(name):
                adapters.append((name, ''))
        return adapters

    def _run_wmic(self) -> str:
        """wmic 兜底（旧系统/精简系统仍可用）"""
        try:
            r = subprocess.run(
                ['wmic', 'path', 'win32_VideoController', 'get',
                 'Name,DriverVersion', '/format:csv'],
                stdin=subprocess.DEVNULL, capture_output=True, text=True,
                encoding='utf-8', errors='replace',
                timeout=10, **pc.no_window_kwargs()
            )
            return r.stdout or ''
        except (OSError, subprocess.SubprocessError):
            return ''

    def _run_powershell(self, command: str) -> str:
        """执行一段 PowerShell（不可用时返回空串）"""
        exe = shutil.which('powershell') or shutil.which('pwsh')
        if not exe:
            return ''
        try:
            r = subprocess.run(
                [exe, '-NoProfile', '-NonInteractive', '-Command', command],
                stdin=subprocess.DEVNULL, capture_output=True, text=True,
                encoding='utf-8', errors='replace',
                timeout=15, **pc.no_window_kwargs()
            )
            if r.returncode != 0:
                logger.debug(f"PowerShell 探测显卡失败: {(r.stderr or '').strip()[:200]}")
                return ''
            return r.stdout or ''
        except (OSError, subprocess.SubprocessError):
            return ''

    # ── 编码器实测 ──

    def _verify_gpu_encoder(self, encoder: str) -> bool:
        """用 1 帧实测确认编码器真正可用（无显卡时 nvenc/amf/qsv 会加载失败）。

        测试帧必须 >= 128x128：NVENC 对 H.264/HEVC/AV1 有最小帧尺寸下限，
        64x64 会报 "Frame Dimension less than the minimum supported value"。
        VAAPI 走带 ``-vaapi_device`` + ``hwupload`` 的专用实测。
        """
        return self._verify_gpu_encoder_detail(encoder)[0]

    def _verify_gpu_encoder_detail(self, encoder: str) -> Tuple[bool, str]:
        """实测硬件编码器（1 帧 lavfi）；失败时返回 FFmpeg 错误输出用于归类原因

        VAAPI 编码器必须把软件帧上传到 VA 设备（``-vaapi_device`` + ``hwupload``），
        否则任何机器上都会失败，因此单独走 :meth:`_verify_vaapi_encoder`。
        """
        if (encoder or '').lower().endswith('_vaapi'):
            return self._verify_vaapi_encoder(encoder)
        ffmpeg = self.ffmpeg_path or ''
        try:
            r = subprocess.run(
                [ffmpeg, '-hide_banner', '-loglevel', 'error',
                 '-f', 'lavfi', '-i', 'color=size=256x256:rate=1:duration=1',
                 '-frames:v', '1', '-c:v', encoder, '-f', 'null', '-'],
                stdin=subprocess.DEVNULL, capture_output=True, text=True,
                encoding='utf-8', errors='replace',
                timeout=10, **pc.no_window_kwargs()
            )
            if r.returncode == 0:
                return True, ''
            err = '\n'.join((r.stderr or '').strip().splitlines()[:4])
            logger.debug(f"GPU 编码器实测失败 {encoder}: {err}")
            return False, err
        except (OSError, subprocess.SubprocessError) as e:
            logger.debug(f"GPU 编码器实测异常 {encoder}: {e}")
            return False, str(e)

    def _verify_vaapi_encoder(self, encoder: str) -> Tuple[bool, str]:
        """实测 VAAPI 编码器：逐个渲染节点尝试 1 帧 hwupload 编码

        没有 ``/dev/dri/renderD*`` 说明系统没有可用的 VA 设备（常见于容器或
        未安装显卡驱动），返回的错误文本会被 :meth:`_classify_gpu_failure`
        归类为运行库/驱动缺失，并回退 CPU 编码。

        Args:
            encoder: VAAPI 编码器名（如 ``h264_vaapi``）

        Returns:
            Tuple[bool, str]: (是否可用, 失败时的 FFmpeg 错误输出)
        """
        devices = vaapi_devices()
        if not devices:
            return False, 'no VA display found（未找到 /dev/dri/renderD128）'
        last_detail = ''
        ffmpeg = self.ffmpeg_path or ''
        for device in devices:
            try:
                r = subprocess.run(
                    [ffmpeg, '-hide_banner', '-loglevel', 'error',
                     '-vaapi_device', device,
                     '-f', 'lavfi', '-i', 'color=size=256x256:rate=1:duration=1',
                     '-vf', 'format=nv12,hwupload',
                     '-frames:v', '1', '-c:v', encoder, '-f', 'null', '-'],
                    stdin=subprocess.DEVNULL, capture_output=True, text=True,
                    encoding='utf-8', errors='replace',
                    timeout=10, **pc.no_window_kwargs()
                )
            except (OSError, subprocess.SubprocessError) as e:
                last_detail = str(e)
                continue
            if r.returncode == 0:
                return True, ''
            last_detail = '\n'.join((r.stderr or '').strip().splitlines()[:4])
            logger.debug(f"VAAPI 编码器实测失败 {encoder} ({device}): {last_detail}")
        return False, last_detail

    @property
    def hwaccel(self) -> Optional[str]:
        return self._hwaccel

    @property
    def gpu_name(self) -> str:
        return _GPU_DISPLAY_NAMES.get(self.gpu_type or '', '')
