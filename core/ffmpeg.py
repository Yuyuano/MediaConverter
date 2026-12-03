import os
import re
import shutil
import sys
import hashlib
import subprocess
import logging
from pathlib import Path
from typing import Optional, Tuple

logger = logging.getLogger('MediaConverter')

_VERSION_RE = re.compile(r'ffmpeg version (\S+)')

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

    def detect_gpu(self) -> Tuple[Optional[str], Optional[str]]:
        if not self.ffmpeg_path:
            return None, None
        cache_key = _gpu_cache_key(self.ffmpeg_path)
        if cache_key in _GPU_DETECT_CACHE:
            self.gpu_type, self._hwaccel = _GPU_DETECT_CACHE[cache_key]
            return self.gpu_type, self._hwaccel
        try:
            r = subprocess.run(
                [self.ffmpeg_path, '-encoders'], capture_output=True,
                text=True, encoding='utf-8', errors='replace',
                timeout=10, creationflags=subprocess.CREATE_NO_WINDOW
            )
            output = r.stdout
            candidates = [
                ('nvidia', ['h264_nvenc', 'hevc_nvenc', 'av1_nvenc'], 'cuda'),
                ('amd', ['h264_amf', 'hevc_amf', 'av1_amf'], 'd3d11va'),
                ('intel', ['h264_qsv', 'hevc_qsv', 'av1_qsv'], 'qsv'),
            ]
            for gpu_type, encoders, hwaccel in candidates:
                encoder = next((e for e in encoders if e in output), None)
                if encoder and self._verify_gpu_encoder(encoder):
                    self.gpu_type, self._hwaccel = gpu_type, hwaccel
                    break
        except (OSError, subprocess.SubprocessError):
            pass
        _GPU_DETECT_CACHE[cache_key] = (self.gpu_type, self._hwaccel)
        return self.gpu_type, self._hwaccel

    def _verify_gpu_encoder(self, encoder: str) -> bool:
        """用 1 帧实测确认编码器真正可用（无显卡时 nvenc/amf/qsv 会加载失败）。

        测试帧必须 >= 128x128：NVENC 对 H.264/HEVC/AV1 有最小帧尺寸下限，
        64x64 会报 "Frame Dimension less than the minimum supported value"。
        """
        try:
            r = subprocess.run(
                [self.ffmpeg_path, '-hide_banner', '-loglevel', 'error',
                 '-f', 'lavfi', '-i', 'color=size=256x256:rate=1:duration=1',
                 '-frames:v', '1', '-c:v', encoder, '-f', 'null', '-'],
                capture_output=True, text=True, encoding='utf-8', errors='replace',
                timeout=10, creationflags=subprocess.CREATE_NO_WINDOW
            )
            if r.returncode != 0:
                err = '\n'.join((r.stderr or '').strip().splitlines()[:3])
                logger.debug(f"GPU 编码器实测失败 {encoder}: {err}")
            return r.returncode == 0
        except (OSError, subprocess.SubprocessError):
            return False

    @property
    def hwaccel(self) -> Optional[str]:
        return self._hwaccel

    @property
    def gpu_name(self) -> str:
        names = {'nvidia': 'NVIDIA (NVENC)', 'amd': 'AMD (AMF)', 'intel': 'Intel (QSV)'}
        return names.get(self.gpu_type, '')
