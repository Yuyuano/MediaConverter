import os
import json
import math
import re
import time
import subprocess
import logging
import threading
from collections import OrderedDict
from pathlib import Path
from typing import List, Optional, Dict

from .options import ConvertOptions
from .constants import FFMPEG_SUBPROCESS_TIMEOUT
from . import platform_compat as pc

logger = logging.getLogger('MediaConverter')

_CROP_DETECT_RE = re.compile(r'crop=(\d+):(\d+):(\d+):(\d+)')

_INFO_CACHE_MAX = 200
_KEYFRAME_CACHE_MAX = 50
#: 失败探测负缓存 TTL（秒）：批处理里的坏文件不必每次重新等 ffprobe 超时
_FAILED_CACHE_TTL = 30.0
_FAILED_CACHE_MAX = 200
#: 探测子进程超时后 kill 的二次回收等待；communicate 二次等待上限
_CAPTURE_KILL_WAIT = 5

# ffprobe JSON 里合法的 pts_time 行（解析失败时的兜底路径）
_JSON_PTS_RE = re.compile(r'"pts_time"\s*:\s*"([\d.]+)"')


def parse_keyframe_times(payload: str) -> List[float]:
    """解析 ``ffprobe -show_entries frame=pts_time -of json`` 输出为时间戳列表

    对 JSON 损坏的输入回退到正则提取，保证「拿不到列表」时返回空列表而不是
    抛异常（关键帧吸附是可选增强，不能拖垮剪辑页）。

    Args:
        payload: ffprobe 的 stdout

    Returns:
        List[float]: 升序去重的关键帧时间戳（秒）
    """
    if not payload or not payload.strip():
        return []
    values: List[float] = []
    try:
        data = json.loads(payload)
        if not isinstance(data, dict):
            # 顶层不是对象（如 "[]" / "5"）时 data.get 会 AttributeError；
            # 本函数契约是「失败返回空列表」，不能把异常抛给调用方。
            return []
        frames = data.get('frames') or []
        for frame in frames:
            if not isinstance(frame, dict):
                continue
            raw = frame.get('pts_time')
            if raw is None:
                continue
            try:
                number = float(raw)
            except (TypeError, ValueError):
                continue
            if number >= 0:
                values.append(number)
    except (json.JSONDecodeError, ValueError, TypeError):
        for raw in _JSON_PTS_RE.findall(payload):
            try:
                number = float(raw)
            except (TypeError, ValueError):
                continue
            if number >= 0:
                values.append(number)
    return sorted(set(round(value, 6) for value in values))



def parse_streams(payload: str) -> List[Dict]:
    """解析 ffprobe ``-show_entries stream=... -of json`` 输出为轨道列表

    Returns:
        List[Dict]: 每项含 ``index / type / codec / language / title``；
            解析失败返回空列表
    """
    if not payload or not payload.strip():
        return []
    try:
        data = json.loads(payload)
    except (json.JSONDecodeError, ValueError, TypeError):
        return []
    if not isinstance(data, dict):
        # 顶层不是对象（如 "[]" / "5"）时 data.get 会 AttributeError / TypeError；
        # 本函数契约是「解析失败返回空列表」。
        return []
    streams = []
    for stream in data.get('streams') or []:
        if not isinstance(stream, dict):
            continue
        tags = stream.get('tags') or {}
        if not isinstance(tags, dict):
            tags = {}
        raw_index = stream.get('index')
        if raw_index is None:
            continue
        try:
            index = int(raw_index)
        except (TypeError, ValueError):
            continue
        streams.append({
            'index': index,
            'type': str(stream.get('codec_type') or ''),
            'codec': str(stream.get('codec_name') or ''),
            'language': str(tags.get('language') or ''),
            'title': str(tags.get('title') or ''),
        })
    return streams


class MediaProbe:
    """ffprobe 信息探测、缩略图提取、裁剪检测（带 filepath LRU 缓存）"""

    def __init__(self, ffmpeg_mgr, process_start=None, process_end=None):
        self._mgr = ffmpeg_mgr
        self._info_cache: OrderedDict[tuple, dict] = OrderedDict()
        self._keyframe_cache: OrderedDict[tuple, List[float]] = OrderedDict()
        self._failed_cache: OrderedDict[tuple, float] = OrderedDict()
        # ConversionQueue 会在线程池里共享同一个 MediaConverter / MediaProbe，
        # OrderedDict 的 get + move_to_end + popitem 组合不是原子的（会抛 KeyError）。
        self._cache_lock = threading.Lock()
        # 让 crop / 缩略图这类子进程也能被 converter.cleanup() 终止，
        # 否则退出应用后它们会变成孤儿进程继续占 CPU。
        self._process_start = process_start
        self._process_end = process_end
        self._active_lock = threading.Lock()
        self._active_processes: set = set()

    def cancel_active(self) -> None:
        """终止本探测实例正在运行的 ffprobe/ffmpeg（退出 / 切视频时收尸）。

        kill 后短暂 ``wait(timeout=1)`` 回收；持有线程的 ``_run_capture`` 仍会在
        finally 中兜底回收，避免僵尸进程或线程卡住时不断积累。
        """
        with self._active_lock:
            processes = list(self._active_processes)
        for process in processes:
            try:
                process.kill()
            except (OSError, ValueError):
                continue
            try:
                process.wait(timeout=1)
            except (OSError, subprocess.TimeoutExpired, ValueError):
                pass

    @property
    def _ffmpeg_path(self) -> Optional[str]:
        return self._mgr.ffmpeg_path

    @property
    def _ffprobe_path(self) -> Optional[str]:
        return self._mgr.ffprobe_path

    @staticmethod
    def _cache_key(filepath: str) -> tuple:
        """缓存键：绝对路径 + 文件指纹（同名文件被替换后必须重新探测）"""
        absolute = os.path.abspath(filepath)
        try:
            stat = os.stat(absolute)
            return (os.path.normcase(absolute), stat.st_mtime_ns, stat.st_size)
        except OSError:
            return (os.path.normcase(absolute), 0, 0)

    def _cache_get(self, key: tuple) -> Optional[dict]:
        with self._cache_lock:
            info = self._info_cache.get(key)
            if info is not None:
                self._info_cache.move_to_end(key)
            return info

    def _cache_put(self, key: tuple, info: dict):
        with self._cache_lock:
            self._info_cache[key] = info
            self._info_cache.move_to_end(key)
            while len(self._info_cache) > _INFO_CACHE_MAX:
                self._info_cache.popitem(last=False)

    def _failed_cache_hit(self, key: tuple) -> bool:
        """负缓存命中判断（过期即删）"""
        with self._cache_lock:
            stamp = self._failed_cache.get(key)
            if stamp is None:
                return False
            if time.monotonic() - stamp >= _FAILED_CACHE_TTL:
                self._failed_cache.pop(key, None)
                return False
            self._failed_cache.move_to_end(key)
            return True

    def _failed_cache_put(self, key: tuple) -> None:
        with self._cache_lock:
            self._failed_cache[key] = time.monotonic()
            self._failed_cache.move_to_end(key)
            while len(self._failed_cache) > _FAILED_CACHE_MAX:
                self._failed_cache.popitem(last=False)

    def _failed_cache_clear(self, key: tuple) -> None:
        with self._cache_lock:
            self._failed_cache.pop(key, None)

    def get_info(self, filepath: str) -> dict:
        key = self._cache_key(filepath)
        cached = self._cache_get(key)
        if cached is not None:
            # 返回副本：调用方修改结果不能污染共享缓存（队列线程池共享同一实例）
            return dict(cached)
        if self._failed_cache_hit(key):
            return {}
        info = self._probe_raw(filepath)
        if info:
            self._failed_cache_clear(key)
            self._cache_put(key, dict(info))
            return dict(info)
        # 只有 ffprobe 真正可用时的失败才进入负缓存；初始化前（路径为空）
        # 不能缓存失败，否则 ffprobe 就绪后 TTL 内仍拿不到信息。
        if self._ffprobe_path:
            self._failed_cache_put(key)
        return {}

    def _probe_raw(self, filepath: str) -> dict:
        if not self._ffprobe_path:
            return {}
        filepath = os.path.abspath(filepath)
        cmd = [
            self._ffprobe_path, '-v', 'error',
            '-show_entries',
            'stream=codec_type,codec_name,width,height,duration,r_frame_rate,bit_rate:'
            'format=duration,size,bit_rate,format_name',
            '-of', 'json',
            filepath
        ]
        try:
            returncode, stdout, _stderr = self._run_capture(
                cmd, FFMPEG_SUBPROCESS_TIMEOUT)
            if returncode != 0 or not (stdout or '').strip():
                return {}
            data = json.loads(stdout)
            return self._flatten_info(data)
        except (OSError, subprocess.SubprocessError, json.JSONDecodeError,
                ValueError, TypeError, AttributeError):
            return {}

    def _flatten_info(self, data: dict) -> dict:
        """把 ffprobe JSON 压平为摘要字典；非对象/异常形状一律容错返回空结构

        同时提取首个视频流摘要与首个音频流编码（``audio_codec``），供命令
        构建判断能否 ``-c:a copy`` 直接复制音频。
        """
        if not isinstance(data, dict):
            return {}
        info = {}
        streams = data.get('streams') or []
        if isinstance(streams, list):
            video = None
            audio_codec = None
            for stream in streams:
                if not isinstance(stream, dict):
                    continue
                kind = stream.get('codec_type')
                if kind == 'video' and video is None:
                    video = stream
                elif kind == 'audio' and audio_codec is None:
                    codec = stream.get('codec_name')
                    if codec:
                        audio_codec = str(codec)
            if video is None:
                # 兼容旧调用 / 测试桩：没有 codec_type 字段时按首个流当视频流
                first = streams[0] if streams else None
                if (isinstance(first, dict)
                        and first.get('codec_type') in (None, '')):
                    video = first
            if video is not None:
                for k in ('width', 'height', 'duration', 'r_frame_rate',
                          'codec_name', 'bit_rate'):
                    if k in video and video[k] is not None:
                        info[k] = str(video[k])
            if audio_codec:
                info['audio_codec'] = audio_codec
        fmt = data.get('format') or {}
        if isinstance(fmt, dict):
            for k in ('duration', 'size', 'bit_rate', 'format_name'):
                if k in fmt and fmt[k] is not None:
                    info[k] = str(fmt[k])
        return info

    def get_cached_info(self, filepath: str) -> dict:
        """只读文件信息缓存（不触发 ffprobe）；未命中返回空字典

        供命令构建判断源音频编码等「可选优化」使用：不发额外子进程，
        预探测过（导入文件时的 InfoWorker）就有结果，否则保守回退。
        """
        cached = self._cache_get(self._cache_key(filepath))
        return dict(cached) if cached is not None else {}

    def get_duration(self, filepath: str) -> float:
        info = self.get_info(filepath)
        if info:
            try:
                value = float(info.get('duration', 0) or 0)
                return value if math.isfinite(value) and value >= 0 else 0.0
            except (ValueError, TypeError):
                return 0.0
        if not self._ffprobe_path:
            return 0.0
        filepath = os.path.abspath(filepath)
        cmd = [
            self._ffprobe_path, '-v', 'error',
            '-show_entries', 'format=duration',
            '-of', 'default=noprint_wrappers=1:nokey=1',
            filepath
        ]
        try:
            returncode, stdout, _stderr = self._run_capture(
                cmd, FFMPEG_SUBPROCESS_TIMEOUT)
            if returncode != 0:
                return 0.0
            text = (stdout or '').strip()
            if not text:
                return 0.0
            value = float(text)
            return value if math.isfinite(value) and value >= 0 else 0.0
        except (OSError, subprocess.SubprocessError, ValueError):
            return 0.0

    def _cache_get_cached(self, cache: OrderedDict, key: tuple):
        """通用 LRU 读取（与 ``_cache_get`` 同锁，返回 None 表示未命中）"""
        with self._cache_lock:
            value = cache.get(key)
            if value is not None:
                cache.move_to_end(key)
            return value

    def _cache_put_cached(self, cache: OrderedDict, key: tuple, value,
                          max_size: int):
        with self._cache_lock:
            cache[key] = value
            cache.move_to_end(key)
            while len(cache) > max_size:
                cache.popitem(last=False)

    def get_keyframes(self, filepath: str) -> List[float]:
        """探测视频的关键帧时间戳（剪辑时间轴吸附 / 流复制校验用）

        使用 ``ffprobe -skip_frame nokey`` 只读关键帧，不触发解码；结果按
        「绝对路径 + 文件指纹」缓存 50 条，文件被替换后自动失效。探测失败
        / 超时返回空列表（吸附是可选增强，不阻塞主流程）。

        Args:
            filepath: 视频路径

        Returns:
            List[float]: 升序关键帧时间戳（秒）；无结果时为空列表
        """
        if not self._ffprobe_path:
            return []
        key = self._cache_key(filepath)
        cached = self._cache_get_cached(self._keyframe_cache, key)
        if cached is not None:
            return list(cached)
        cmd = [
            self._ffprobe_path, '-v', 'error',
            '-select_streams', 'v:0',
            '-skip_frame', 'nokey',
            '-show_entries', 'frame=pts_time',
            '-of', 'json',
            os.path.abspath(filepath),
        ]
        try:
            _code, stdout, _err = self._run_capture(
                cmd, FFMPEG_SUBPROCESS_TIMEOUT * 2)
        except (OSError, subprocess.SubprocessError, ValueError):
            return []
        frames = parse_keyframe_times(stdout)
        self._cache_put_cached(
            self._keyframe_cache, key, frames, _KEYFRAME_CACHE_MAX)
        return list(frames)

    def get_streams(self, filepath: str) -> List[Dict]:
        """探测音轨 / 字幕轨列表（多轨选择 UI 用）

        Args:
            filepath: 媒体文件路径

        Returns:
            List[Dict]: 轨道摘要；探测失败返回空列表
        """
        if not self._ffprobe_path:
            return []
        cmd = [
            self._ffprobe_path, '-v', 'error',
            '-show_entries',
            'stream=index,codec_type,codec_name:stream_tags=language,title',
            '-of', 'json', os.path.abspath(filepath),
        ]
        try:
            _code, stdout, _err = self._run_capture(
                cmd, FFMPEG_SUBPROCESS_TIMEOUT)
        except (OSError, subprocess.SubprocessError, ValueError):
            return []
        return parse_streams(stdout)

    def get_file_summary(self, filepath: str) -> Dict:
        info = self.get_info(filepath)
        if not info:
            return {'valid': False}
        try:
            codec = info.get('codec_name', 'unknown').upper()
            width = int(info.get('width', 0) or 0)
            height = int(info.get('height', 0) or 0)
            duration_sec = float(info.get('duration', 0) or 0)
            size_bytes = int(info.get('size', 0) or 0)
            bitrate = int(info.get('bit_rate', 0) or 0)
            fps = 0.0
            r_frame_rate = info.get('r_frame_rate', '')
            if r_frame_rate and '/' in r_frame_rate:
                num, den = r_frame_rate.split('/', 1)
                if float(den) != 0:
                    fps = round(float(num) / float(den), 2)
            elif r_frame_rate:
                try:
                    fps = round(float(r_frame_rate), 2)
                except ValueError:
                    fps = 0.0
        except (ValueError, TypeError):
            codec = 'unknown'
            width = height = duration_sec = size_bytes = bitrate = fps = 0

        size_mb = size_bytes / (1024 * 1024)
        return {
            'valid': True,
            'codec': codec,
            'format_name': info.get('format_name', 'unknown'),
            'width': width,
            'height': height,
            'duration': duration_sec,
            'size_bytes': size_bytes,
            'size_mb': size_mb,
            'bitrate': bitrate,
            'fps': fps,
        }

    def estimate_output_size(self, input_file: str, opts: ConvertOptions) -> Optional[float]:
        info = self.get_info(input_file)
        if not info:
            return None
        try:
            duration = float(info.get('duration', 0) or 0)
            if not math.isfinite(duration) or duration <= 0:
                return None
            if opts.bitrate:
                bitrate_str = opts.bitrate.lower()
                if bitrate_str.endswith('m'):
                    bitrate = float(bitrate_str[:-1]) * 1000000
                elif bitrate_str.endswith('k'):
                    bitrate = float(bitrate_str[:-1]) * 1000
                else:
                    bitrate = float(bitrate_str)
                if not math.isfinite(bitrate) or bitrate < 0:
                    return None
                total_bits = bitrate * duration
                size_mb = (total_bits / 8) / (1024 * 1024)
                audio_bitrate: float = 128000
                if opts.audio_bitrate:
                    ab_str = opts.audio_bitrate.lower()
                    if ab_str.endswith('k'):
                        audio_bitrate = float(ab_str[:-1]) * 1000
                    elif ab_str.endswith('m'):
                        audio_bitrate = float(ab_str[:-1]) * 1000000
                    else:
                        audio_bitrate = float(ab_str)
                if not math.isfinite(audio_bitrate) or audio_bitrate < 0:
                    return None
                audio_size_mb = (audio_bitrate * duration / 8) / (1024 * 1024)
                total_mb = size_mb + audio_size_mb
                return total_mb if math.isfinite(total_mb) and total_mb >= 0 else None
            if opts.quality is not None:
                input_size_mb = int(info.get('size', 0) or 0) / (1024 * 1024)
                quality = float(opts.quality)
                if not math.isfinite(quality):
                    return None
                # 视频质量合法域 0-51；钳制后再算 2**factor，避免 OverflowError
                quality = max(0.0, min(51.0, quality))
                quality_factor = (23 - quality) / 6
                estimated = input_size_mb * (2 ** quality_factor)
                return estimated if math.isfinite(estimated) and estimated >= 0 else None
        except (ValueError, ZeroDivisionError, TypeError, OverflowError,
                ArithmeticError) as e:
            logger.debug(f"无法估算输出大小: {e}")
        return None

    @staticmethod
    def _kill_and_reap(process) -> None:
        """kill 并等待回收子进程（超时 / 异常路径收尸用）"""
        try:
            process.kill()
        except (OSError, ValueError, AttributeError):
            pass
        try:
            process.wait(timeout=_CAPTURE_KILL_WAIT)
        except (OSError, subprocess.TimeoutExpired, ValueError, AttributeError):
            pass

    @staticmethod
    def _close_process_pipes(process) -> None:
        for stream_name in ('stdout', 'stderr', 'stdin'):
            stream = getattr(process, stream_name, None)
            close = getattr(stream, 'close', None)
            if callable(close):
                try:
                    close()
                except (OSError, ValueError):
                    pass

    def _run_capture(self, cmd: list, timeout: int):
        """运行 ffmpeg 并收集输出；子进程登记到 converter 的活跃进程表。

        stdin 固定为 DEVNULL（不与父进程 / TUI 终端共享 stdin）；超时先 kill 再
        ``communicate(timeout=5)``，若孙进程仍占着管道则关闭管道并 wait 收尸，
        不会永久阻塞。登记与注销都在 try/finally 内，``process_start`` 抛错也
        不会泄漏子进程。

        Returns:
            Tuple[int, str, str]: (returncode, stdout, stderr)
        """
        process = subprocess.Popen(
            cmd, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, encoding='utf-8', errors='replace',
            **pc.no_window_kwargs())
        registered = False
        try:
            with self._active_lock:
                self._active_processes.add(process)
            registered = True
            if self._process_start is not None:
                self._process_start(process)
            try:
                stdout, stderr = process.communicate(timeout=timeout)
            except subprocess.TimeoutExpired:
                self._kill_and_reap(process)
                try:
                    stdout, stderr = process.communicate(timeout=5)
                except (subprocess.TimeoutExpired, OSError, ValueError):
                    stdout, stderr = '', ''
                    self._close_process_pipes(process)
                    try:
                        process.wait(timeout=2)
                    except (OSError, subprocess.TimeoutExpired):
                        pass
            return process.returncode, stdout or '', stderr or ''
        finally:
            try:
                if process.poll() is None:
                    self._kill_and_reap(process)
            except (OSError, ValueError):
                pass
            self._close_process_pipes(process)
            if registered:
                with self._active_lock:
                    self._active_processes.discard(process)
                if self._process_end is not None:
                    self._process_end(process)

    def detect_crop(self, filepath: str) -> Optional[Dict]:
        if not self._ffmpeg_path:
            return None
        cmd = [self._ffmpeg_path, '-hide_banner', '-nostats', '-an',
               '-i', os.path.abspath(filepath), '-vf', 'cropdetect=24:2',
               '-f', 'null', '-']
        # cropdetect 要解码整段视频，固定 30s 对长片（2 小时 4K）必然超时，
        # 会静默返回 None、UI 显示「未检测到黑边」。按时长线性放宽并设上限。
        try:
            duration = float(self.get_duration(filepath) or 0.0)
        except (OSError, ValueError, TypeError):
            duration = 0.0
        timeout = FFMPEG_SUBPROCESS_TIMEOUT
        if duration > 0:
            timeout = int(min(1800.0, max(float(FFMPEG_SUBPROCESS_TIMEOUT),
                                          duration * 2 + 120)))
        try:
            _code, _out, stderr = self._run_capture(cmd, timeout)
        except (OSError, subprocess.SubprocessError, ValueError):
            return None
        for line in reversed(stderr.split('\n')):
            m = _CROP_DETECT_RE.search(line)
            if m:
                return {'w': int(m.group(1)), 'h': int(m.group(2)),
                        'x': int(m.group(3)), 'y': int(m.group(4))}
        return None

    def extract_thumbnail(self, input_file: str, output_image: str, time_sec: float = 1.0) -> bool:
        if not self._ffmpeg_path:
            return False
        cmd = [self._ffmpeg_path, '-hide_banner', '-loglevel', 'error', '-y',
               '-ss', str(time_sec), '-i', os.path.abspath(input_file),
               '-frames:v', '1', '-an', '-update', '1', '-q:v', '2', output_image]
        try:
            code, _out, _err = self._run_capture(cmd, FFMPEG_SUBPROCESS_TIMEOUT)
        except (OSError, subprocess.SubprocessError):
            return False
        return code == 0

    def export_file_info(self, input_file: str, output_path: str, format: str = 'txt') -> bool:
        info = self.get_file_summary(input_file)
        if not info or not info.get('valid'):
            return False
        try:
            with open(output_path, 'w', encoding='utf-8') as f:
                if format == 'json':
                    json.dump(info, f, ensure_ascii=False, indent=2)
                else:
                    path = Path(input_file)
                    f.write(f"文件: {path.name}\n")
                    f.write(f"路径: {input_file}\n")
                    f.write(f"大小: {info.get('size_mb', 0):.2f} MB\n")
                    f.write(f"格式: {info.get('format_name', 'unknown')}\n")
                    f.write(f"编码: {info.get('codec', 'unknown')}\n")
                    f.write(f"分辨率: {info.get('width', 0)}x{info.get('height', 0)}\n")
                    if info.get('fps'):
                        f.write(f"帧率: {info['fps']:.2f} fps\n")
                    dur = info.get('duration', 0)
                    if dur:
                        hrs, rem = divmod(int(dur), 3600)
                        mins, secs = divmod(rem, 60)
                        f.write(f"时长: {hrs}:{mins:02d}:{secs:02d}\n")
                    br = info.get('bitrate', 0)
                    if br:
                        f.write(f"比特率: {br/1000:.0f} kbps\n")
            return True
        except (OSError, ValueError) as e:
            logger.error(f"导出文件信息失败: {e}")
            return False
