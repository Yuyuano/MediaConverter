import json
import os
import re
import shutil
import sys
import hashlib
import subprocess
import logging
from dataclasses import dataclass, replace
from pathlib import Path
from typing import List, Optional, Tuple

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
_GPU_DISPLAY_NAMES = {'nvidia': 'NVIDIA (NVENC)', 'amd': 'AMD (AMF)', 'intel': 'Intel (QSV)'}
_GPU_VENDOR_LABELS = {'nvidia': 'NVIDIA', 'amd': 'AMD', 'intel': 'Intel'}

# 硬件编码候选：厂商 → (编码器列表, 硬件解码器)
_GPU_CANDIDATES = (
    ('nvidia', ['h264_nvenc', 'hevc_nvenc', 'av1_nvenc'], 'cuda'),
    ('amd', ['h264_amf', 'hevc_amf', 'av1_amf'], 'd3d11va'),
    ('intel', ['h264_qsv', 'hevc_qsv', 'av1_qsv'], 'qsv'),
)

# 显卡名称厂商识别（WMI / nvidia-smi 返回值）
_VENDOR_PATTERNS = (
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

    hardware_type: Optional[str] = None     # 'nvidia' / 'amd' / 'intel' / None（物理硬件类型）
    hardware_name: str = ''                 # 如 'NVIDIA GeForce RTX 4060'（识别不到时为空）
    driver_version: str = ''                # 如 '566.36'（识别不到时为空）
    required_version: str = ''              # 驱动过旧时 FFmpeg 要求的最低驱动版本，如 '610.00'
    encoder: Optional[str] = None           # 可用时的硬件编码器，如 'h264_nvenc'
    hwaccel: Optional[str] = None           # 对应硬件解码器，如 'cuda'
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
        """厂商展示名（'NVIDIA' / 'AMD' / 'Intel'）"""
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
    _GPU_DETECT_CACHE.clear()


class FFmpegManager:
    """FFmpeg 路径查找与 GPU 检测"""

    def __init__(self):
        if getattr(sys, 'frozen', False):
            self.base_dir = Path(sys._MEIPASS)
            self.app_dir = Path(sys.executable).parent
        else:
            self.base_dir = Path(__file__).parent.parent
            self.app_dir = self.base_dir
        self.ffmpeg_path: Optional[str] = None
        self.ffprobe_path: Optional[str] = None
        self.gpu_type: Optional[str] = None
        self._hwaccel: Optional[str] = None
        self._gpu_status: GPUStatus = _default_status()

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

        # 兜底：PATH 中 where ffmpeg（candidate_paths 已含 shutil.which，
        # 这里保留旧行为以兼容个别 PATH 特殊情况）
        try:
            result = subprocess.run(
                ['where', 'ffmpeg'], capture_output=True, text=True,
                encoding='utf-8', errors='replace',
                creationflags=subprocess.CREATE_NO_WINDOW
            )
            if result.returncode == 0:
                path = result.stdout.strip().split('\n')[0]
                if self._verify(path):
                    self.ffmpeg_path = path
                    self._find_ffprobe()
                    self._verify_ffmpeg_hash()
                    return self.ffmpeg_path
        except (OSError, subprocess.SubprocessError):
            pass
        return None

    def _verify_ffmpeg_hash(self):
        if not self.ffmpeg_path:
            return
        try:
            hash_file = self.app_dir / "ffmpeg.sha256"
            if not hash_file.exists():
                hash_file.write_text(self._file_sha256(self.ffmpeg_path), encoding='utf-8')
                return
            try:
                st = os.stat(self.ffmpeg_path)
                fast_fingerprint = f"{st.st_mtime_ns}-{st.st_size}"
            except OSError:
                fast_fingerprint = None
            lines = hash_file.read_text(encoding='utf-8').strip().splitlines()
            stored_hash = lines[0] if lines else ''
            if fast_fingerprint is not None and len(lines) == 2 and lines[1] == fast_fingerprint:
                return
            current_hash = self._file_sha256(self.ffmpeg_path)
            if stored_hash != current_hash:
                logger.warning(
                    f"FFmpeg 二进制指纹已变更!\n"
                    f"  文件: {self.ffmpeg_path}\n"
                    f"  记录: {stored_hash}\n"
                    f"  当前: {current_hash}"
                )
            if fast_fingerprint is not None:
                hash_file.write_text(f"{current_hash}\n{fast_fingerprint}", encoding='utf-8')
        except OSError as e:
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
        probe = base / 'ffprobe.exe'
        if probe.exists():
            if self._verify_ffprobe(str(probe)):
                self.ffprobe_path = str(probe)
                return
        # PATH 搜索（shutil.which 跨平台；where 兜底旧行为）
        found = shutil.which('ffprobe')
        if found and self._verify_ffprobe(found):
            self.ffprobe_path = found
            return
        try:
            result = subprocess.run(
                ['where', 'ffprobe'], capture_output=True, text=True,
                encoding='utf-8', errors='replace',
                creationflags=subprocess.CREATE_NO_WINDOW
            )
            if result.returncode == 0:
                path = result.stdout.strip().split('\n')[0]
                if self._verify_ffprobe(path):
                    self.ffprobe_path = path
                    return
        except (OSError, subprocess.SubprocessError):
            pass
        self.ffprobe_path = None

    def _verify_ffprobe(self, path: str) -> bool:
        try:
            r = subprocess.run(
                [path, '-version'], capture_output=True,
                text=True, encoding='utf-8', errors='replace',
                timeout=5, creationflags=subprocess.CREATE_NO_WINDOW
            )
            return r.returncode == 0 and 'version' in r.stdout
        except (OSError, subprocess.SubprocessError):
            return False

    def _verify(self, path: str) -> bool:
        try:
            r = subprocess.run(
                [path, '-version'], capture_output=True,
                text=True, encoding='utf-8', errors='replace',
                timeout=5, creationflags=subprocess.CREATE_NO_WINDOW
            )
            return r.returncode == 0 and 'version' in r.stdout
        except (OSError, subprocess.SubprocessError):
            return False

    def get_version(self) -> str:
        if not self.ffmpeg_path:
            return ""
        try:
            r = subprocess.run(
                [self.ffmpeg_path, '-version'], capture_output=True, text=True,
                encoding='utf-8', errors='replace',
                timeout=5, creationflags=subprocess.CREATE_NO_WINDOW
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
        if cache_key in _GPU_DETECT_CACHE:
            self._apply_status(_GPU_DETECT_CACHE[cache_key])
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
        for gpu_type, encoders, hwaccel in _GPU_CANDIDATES:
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

        # 情况 B：识别到显卡，但没有与之匹配的硬件编码器
        if hw_type not in failures:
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
        gpu_type = hw_type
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

    def _list_encoders(self) -> str:
        """读取 ffmpeg -encoders 输出（失败返回空串）"""
        try:
            r = subprocess.run(
                [self.ffmpeg_path, '-encoders'], capture_output=True,
                text=True, encoding='utf-8', errors='replace',
                timeout=10, creationflags=subprocess.CREATE_NO_WINDOW
            )
            return r.stdout or ''
        except (OSError, subprocess.SubprocessError):
            return ''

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
        """按原因码生成可执行的中文建议（多行）"""
        reason = status.reason
        driver = status.driver_version
        driver_text = f'（当前驱动 {driver}）' if driver else ''
        if reason == GPU_DRIVER_TOO_OLD:
            req = status.required_version or '最新版本'
            lines = [
                f'当前 FFmpeg 的 {vendor} 硬件编码需要驱动 {req} 或更新版本，'
                f'本机显卡驱动过旧{driver_text}。',
                '解决办法一：到显卡厂商官网更新显卡驱动（推荐），更新后重启本程序。',
                '解决办法二：改用 7.x 及更早版本的 FFmpeg（其硬件编码兼容旧驱动），'
                '把 FFMPEG_PATH 环境变量指向该 ffmpeg.exe 后重启程序。',
                '在修复前程序会自动使用 CPU 编码，转换仍可正常完成（只是较慢）。',
            ]
        elif reason == GPU_DRIVER_MISSING:
            lines = [
                f'本机识别到 {display}，但 {vendor} 驱动未安装或加载失败{driver_text}。',
                '请安装/重装显卡驱动后重启本程序；修复前将使用 CPU 编码。',
            ]
        elif reason == GPU_RUNTIME_MISSING:
            lines = [
                f'本机识别到 {display}，但硬件编码运行库缺失或驱动异常{driver_text}。',
                '请更新显卡驱动（AMD Adrenalin / Intel 显卡驱动）后重启本程序；'
                '修复前将使用 CPU 编码。',
            ]
        elif reason == GPU_ENCODER_MISSING:
            lines = [
                f'本机识别到 {display}，但当前 FFmpeg 未编译对应的硬件编码器。',
                '请换用包含 nvenc/amf/qsv 的 FFmpeg 构建，或设置 FFMPEG_PATH 指向本机 FFmpeg；'
                '修复前将使用 CPU 编码。',
            ]
        else:
            lines = [
                f'本机识别到 {display}，但硬件编码实测失败{driver_text}。',
                '请更新显卡驱动后重启程序；若仍然失败，可关闭 GPU 加速改用 CPU 编码。',
            ]
        if status.detail:
            first = status.detail.strip().splitlines()
            if first:
                lines.append(f'FFmpeg 原始错误: {first[0]}')
        return '\n'.join(lines)

    @staticmethod
    def _classify_gpu_failure(encoder: str, detail: str) -> Tuple[str, str]:
        """把 FFmpeg 实测失败输出归类成原因码，并提取要求的最低驱动版本

        Returns:
            Tuple[str, str]: (原因码, 要求的最低驱动版本或空串)
        """
        text = detail or ''
        low = text.lower()
        required = ''
        m = re.search(r'minimum required nvidia driver for nvenc is\s*([\d.]+)', text, re.IGNORECASE)
        if m:
            required = m.group(1).rstrip('.')
        if 'nvenc api version' in low or required or 'minimum required nvidia driver' in low:
            return GPU_DRIVER_TOO_OLD, required
        if 'nvcuda' in low or 'cannot load nvcuda' in low:
            return GPU_DRIVER_MISSING, ''
        if 'amfrt64' in low or ('amf' in encoder.lower() and 'dll' in low):
            return GPU_RUNTIME_MISSING, ''
        if 'mfx' in low or 'libvpl' in low or 'qsv' in encoder.lower():
            return GPU_RUNTIME_MISSING, ''
        return GPU_VERIFY_FAILED, ''

    # ── 硬件探测（nvidia-smi / WMI） ──

    def _probe_gpu_hardware(self) -> Tuple[Optional[str], str, str]:
        """探测本机真实显卡（即使驱动过旧也能识别型号）

        Returns:
            Tuple[Optional[str], str, str]: (厂商, 显卡型号, 驱动版本)
        """
        name, driver = self._probe_nvidia_smi()
        if name:
            return 'nvidia', name, driver
        adapters = self._probe_wmi_adapters()
        for vendor in ('nvidia', 'amd', 'intel'):
            for adapter_name, adapter_driver in adapters:
                if _vendor_of(adapter_name) == vendor:
                    return vendor, adapter_name, adapter_driver
        return None, '', ''

    def _probe_hardware_for(self, vendor: str) -> Tuple[str, str]:
        """探测指定厂商的真实显卡型号与驱动版本（识别不到返回空串）"""
        if vendor == 'nvidia':
            name, driver = self._probe_nvidia_smi()
            if name:
                return name, driver
        for adapter_name, adapter_driver in self._probe_wmi_adapters():
            if _vendor_of(adapter_name) == vendor:
                return adapter_name, adapter_driver
        return '', ''

    def _probe_nvidia_smi(self) -> Tuple[str, str]:
        """通过 nvidia-smi 读取显卡型号与驱动版本（不可用时返回空串）"""
        exe = shutil.which('nvidia-smi')
        if not exe:
            exe = shutil.which('nvidia-smi.exe')
        if not exe:
            candidates = [
                Path(os.environ.get('SystemRoot', 'C:/Windows')) / 'System32' / 'nvidia-smi.exe',
                Path(os.environ.get('ProgramFiles', 'C:/Program Files')) / 'NVIDIA Corporation' / 'NVSMI' / 'nvidia-smi.exe',
            ]
            exe = next((str(p) for p in candidates if p.exists()), None)
        if not exe:
            return '', ''
        try:
            r = subprocess.run(
                [exe, '--query-gpu=name,driver_version', '--format=csv,noheader'],
                capture_output=True, text=True, encoding='utf-8', errors='replace',
                timeout=8, creationflags=subprocess.CREATE_NO_WINDOW
            )
            if r.returncode != 0:
                logger.debug(f"nvidia-smi 不可用: {(r.stderr or '').strip()[:200]}")
                return '', ''
            for line in (r.stdout or '').splitlines():
                line = line.strip()
                if not line:
                    continue
                parts = [p.strip() for p in line.split(',')]
                if len(parts) < 2 or not re.match(r'^\d', parts[1]):
                    # 格式不符（不是 nvidia-smi 的 csv 输出）→ 视为识别失败
                    continue
                return parts[0], parts[1]
        except (OSError, subprocess.SubprocessError):
            return '', ''
        return '', ''

    def _probe_wmi_adapters(self) -> List[Tuple[str, str]]:
        """通过 WMI 枚举显示适配器（型号, 驱动版本），跳过虚拟显卡

        仅 Windows 有效；PowerShell/CIM 都不可用时返回空列表。
        """
        if os.name != 'nt':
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
        if isinstance(data, dict):
            data = [data]
        if isinstance(data, list):
            for item in data:
                if not isinstance(item, dict):
                    continue
                name = str(item.get('Name') or '').strip()
                driver = str(item.get('DriverVersion') or '').strip()
                if name and not _VIRTUAL_ADAPTER_RE.search(name):
                    adapters.append((name, driver))
            if adapters:
                return adapters
        # 非 JSON（wmic 输出）时按行兜底解析
        for line in text.splitlines():
            line = line.strip()
            if not line or ',' not in line:
                continue
            parts = [p.strip() for p in line.split(',')]
            if len(parts) < 3:
                continue
            driver = parts[-1]
            name = parts[-2]
            if name and not _VIRTUAL_ADAPTER_RE.search(name):
                adapters.append((name, driver))
        return adapters

    def _run_wmic(self) -> str:
        """wmic 兜底（旧系统/精简系统仍可用）"""
        try:
            r = subprocess.run(
                ['wmic', 'path', 'win32_VideoController', 'get',
                 'Name,DriverVersion', '/format:csv'],
                capture_output=True, text=True, encoding='utf-8', errors='replace',
                timeout=10, creationflags=subprocess.CREATE_NO_WINDOW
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
                capture_output=True, text=True, encoding='utf-8', errors='replace',
                timeout=15, creationflags=subprocess.CREATE_NO_WINDOW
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
        """
        return self._verify_gpu_encoder_detail(encoder)[0]

    def _verify_gpu_encoder_detail(self, encoder: str) -> Tuple[bool, str]:
        """实测硬件编码器；失败时返回 FFmpeg 的错误输出（前 4 行）用于归类原因"""
        try:
            r = subprocess.run(
                [self.ffmpeg_path, '-hide_banner', '-loglevel', 'error',
                 '-f', 'lavfi', '-i', 'color=size=256x256:rate=1:duration=1',
                 '-frames:v', '1', '-c:v', encoder, '-f', 'null', '-'],
                capture_output=True, text=True, encoding='utf-8', errors='replace',
                timeout=10, creationflags=subprocess.CREATE_NO_WINDOW
            )
            if r.returncode == 0:
                return True, ''
            err = '\n'.join((r.stderr or '').strip().splitlines()[:4])
            logger.debug(f"GPU 编码器实测失败 {encoder}: {err}")
            return False, err
        except (OSError, subprocess.SubprocessError) as e:
            logger.debug(f"GPU 编码器实测异常 {encoder}: {e}")
            return False, str(e)

    @property
    def hwaccel(self) -> Optional[str]:
        return self._hwaccel

    @property
    def gpu_name(self) -> str:
        return _GPU_DISPLAY_NAMES.get(self.gpu_type, '')
