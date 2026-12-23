import math
import re
from typing import Optional

# FFmpeg 进度行：HH:MM:SS.ffffff（小时/分/秒限制位数，避免超长数字触发 int 限制；
# 小数部分可以任意长，计算时只取前 6 位，多余位数直接截断）
_PROGRESS_TIME_RE = re.compile(r'time=(\d{1,6}):(\d{1,3}):(\d{1,3})\.(\d+)')
_PROGRESS_SPEED_RE = re.compile(r'speed=(\d+(?:\.\d+)?)x')

# 用户输入时间串的白名单（parse_time_to_seconds）：只接受
# HH:MM:SS[.fff] / MM:SS[.fff] / SS[.fff]，拒绝 1e5 / nan / inf / 负号
_COLON_TIME_RE = re.compile(r'^(\d{1,6}):(\d{1,3}):(\d{1,3})(?:\.(\d+))?$')
_SHORT_TIME_RE = re.compile(r'^(\d{1,6}):(\d{1,3})(?:\.(\d+))?$')
_SECONDS_RE = re.compile(r'^(\d{1,12})(?:\.(\d+))?$')


def _fraction_seconds(frac: Optional[str]) -> float:
    """把小数秒转成浮点数：只取前 6 位小数（超长小数截断而非抛 ValueError）"""
    if not frac:
        return 0.0
    digits = frac[:6].ljust(6, '0')
    return int(digits) / 1000000


class ProgressParser:
    """FFmpeg 进度行解析与 ETA 计算（纯逻辑，无副作用）"""

    def parse_progress(self, line: str, total_duration: float) -> Optional[int]:
        if not isinstance(line, str):
            return None
        if (not isinstance(total_duration, (int, float))
                or not math.isfinite(total_duration) or total_duration <= 0):
            return None
        match = _PROGRESS_TIME_RE.search(line)
        if match:
            current = self._match_to_seconds(match)
            return min(100, int(current / total_duration * 100))
        return None

    def parse_time_to_seconds(self, time_str: str) -> float:
        """解析时间串为秒；非法 / 非有限输入返回 0.0（不抛异常）"""
        if not isinstance(time_str, str):
            return 0.0
        text = time_str.strip()
        if not text:
            return 0.0
        match = _COLON_TIME_RE.fullmatch(text)
        if match:
            hours, minutes, seconds, frac = match.groups()
            return (int(hours) * 3600 + int(minutes) * 60 + int(seconds)
                    + _fraction_seconds(frac))
        match = _SHORT_TIME_RE.fullmatch(text)
        if match:
            minutes, seconds, frac = match.groups()
            return int(minutes) * 60 + int(seconds) + _fraction_seconds(frac)
        match = _SECONDS_RE.fullmatch(text)
        if match:
            whole, frac = match.groups()
            return int(whole) + _fraction_seconds(frac)
        return 0.0

    def compute_eta(self, line: str, total_duration: float) -> Optional[str]:
        if not isinstance(line, str):
            return None
        if (not isinstance(total_duration, (int, float))
                or not math.isfinite(total_duration) or total_duration <= 0):
            return None
        time_match = _PROGRESS_TIME_RE.search(line)
        speed_match = _PROGRESS_SPEED_RE.search(line)
        if time_match and speed_match:
            try:
                speed = float(speed_match.group(1))
            except (ValueError, OverflowError):
                return None
            if not math.isfinite(speed) or speed <= 0:
                return None
            current = self._match_to_seconds(time_match)
            remaining = max(0, total_duration - current) / speed
            if not math.isfinite(remaining):
                return None
            hrs, rem = divmod(int(remaining), 3600)
            mins, secs = divmod(rem, 60)
            if hrs > 0:
                return f"ETA {hrs}:{mins:02d}:{secs:02d}"
            return f"ETA {mins}:{secs:02d}"
        return None

    def _match_to_seconds(self, match) -> float:
        hours, minutes, seconds, us_str = match.groups()
        # 小数秒超过 6 位时截断（旧实现 rjust(6,'0') 会把 "1234567" 当 1.23 秒，
        # 且在极长小数时触发 int(str) 的位数上限异常）
        return (int(hours) * 3600 + int(minutes) * 60 + int(seconds)
                + _fraction_seconds(us_str))
