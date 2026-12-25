import os
import re
import logging
from pathlib import Path
from typing import Optional, List, Tuple

from . import platform_compat as pc

logger = logging.getLogger('MediaConverter')

SAFE_FFMPEG_FLAGS = {
    '-movflags', '-pix_fmt', '-profile:v', '-level', '-tune',
    '-g', '-bf', '-refs', '-me_method', '-subq', '-trellis',
    '-directpred', '-flags', '-rc-lookahead', '-b_strategy',
    '-coder', '-partitions', '-weightb', '-weightp', '-8x8dct',
    '-fast-pskip', '-mixed-refs', '-keyint_min', '-sc_threshold',
    '-deblock', '-aq-mode', '-aq-strength', '-psy-rd', '-psy',
    '-sar', '-aspect', '-colorspace', '-color_primaries', '-color_trc',
    '-map', '-map_metadata', '-map_chapters',
    '-threads', '-max_muxing_queue_size', '-avoid_negative_ts',
}

SAFE_FFMPEG_BOOL_FLAGS = {'-sn', '-dn', '-an'}


_EXTRA_ARG_DENY_RE = re.compile(r'[;&|`$(){}\\\n\r=<>]')

#: Windows 保留设备名（COM1..COM9 / LPT1..LPT9 等；不区分大小写，带扩展名仍保留）
_WINDOWS_RESERVED_NAMES = frozenset(
    {'CON', 'PRN', 'AUX', 'NUL', 'CLOCK$'}
    | {f'COM{index}' for index in range(1, 10)}
    | {f'LPT{index}' for index in range(1, 10)}
)

#: 尺寸上限（像素）：防止超大尺寸直通 FFmpeg `scale=` 造成内存/显存爆炸
MAX_SIZE_DIMENSION = 16384


def validate_extra_args(extra_args: Optional[List[str]]) -> List[str]:
    """过滤用户附加的 FFmpeg 参数，只保留白名单内的安全标志与安全取值。

    三个关键约束：

    - 非字符串元素（JSON 预设被篡改）直接跳过，不能抛 ``AttributeError``；
    - 带值标志必须紧跟一个合法取值，否则连同标志一起丢弃 —— 旧实现只丢值、
      保留裸标志（``['-map_metadata', 'a=b']`` → ``['-map_metadata']``），
      它会把后面的 token 当值吃掉，甚至把输出路径当值；
    - 布尔标志不消费下一个参数。
    """
    if not extra_args:
        return []
    if not isinstance(extra_args, (list, tuple)):
        logger.warning(f"已过滤非列表的 FFmpeg 附加参数: {type(extra_args).__name__}")
        return []
    safe_args: List[str] = []
    total = len(extra_args)
    index = 0
    while index < total:
        arg = extra_args[index]
        if not isinstance(arg, str):
            logger.warning(f"已过滤非字符串的 FFmpeg 参数: {arg!r}")
            index += 1
            continue
        if arg in SAFE_FFMPEG_BOOL_FLAGS:
            safe_args.append(arg)
            index += 1
            continue
        if arg in SAFE_FFMPEG_FLAGS:
            value = extra_args[index + 1] if index + 1 < total else None
            valid_value = (
                isinstance(value, str)
                and bool(value.strip())
                and not value.startswith('-')
                and not _EXTRA_ARG_DENY_RE.search(value)
            )
            if valid_value:
                safe_args.extend([arg, value])
                index += 2
            else:
                logger.warning(f"已过滤缺少合法取值的 FFmpeg 参数: {arg}")
                index += 1
            continue
        logger.warning(f"已过滤不安全的 FFmpeg 参数: {arg}")
        index += 1
    return safe_args


def _as_path_text(path) -> Optional[str]:
    """把路径参数统一为 str（兼容 PathLike；非法类型返回 None）"""
    if path is None:
        return None
    if isinstance(path, os.PathLike):
        path = os.fspath(path)
    if not isinstance(path, str):
        return None
    return path


def _is_unc_path(path: str) -> bool:
    """是否 UNC / 网络路径（Windows ``\\\\server\\share`` 或 ``//server/share``）"""
    return path.startswith('\\\\') or path.startswith('//')


def _has_reserved_segment(path: str) -> bool:
    """路径中任一目录/文件名是否为 Windows 保留设备名（CON / NUL / COM1 …）

    仅在 Windows 上判定：POSIX 上 ``aux`` / ``con`` / ``nul`` 都是合法的普通
    目录名（Linux/macOS 用户确实会建 ``aux/``），跨平台一律拒绝会让这些目录
    无法作为输出位置。
    """
    if not pc.IS_WINDOWS:
        return False
    for segment in re.split(r'[\\/]+', path):
        if not segment or segment in ('.', '..'):
            continue
        # 设备名判定忽略扩展名与结尾的点/空格：CON.txt / "NUL " 在 Windows 同样保留
        name = segment.rstrip(' .').split('.', 1)[0].strip().upper()
        if name in _WINDOWS_RESERVED_NAMES:
            return True
    return False


def _norm_compare_path(path: str) -> str:
    try:
        return os.path.normcase(os.path.realpath(os.path.abspath(path)))
    except (OSError, ValueError):
        return os.path.normcase(os.path.abspath(path))


def _is_within_root(target: str, root: str) -> bool:
    """target 是否位于 root 之内（展开符号链接、大小写规范化后比较）"""
    try:
        target_norm = _norm_compare_path(target)
        root_norm = _norm_compare_path(root)
        return os.path.commonpath([target_norm, root_norm]) == root_norm
    except (OSError, ValueError):
        return False


def validate_output_filename(filename: str) -> bool:
    """校验单个输出文件名（不含目录）：拒绝保留设备名、路径分隔符与 ADS 冒号"""
    if not isinstance(filename, str):
        return False
    name = filename.rstrip(' .')
    if not name or name in ('.', '..'):
        return False
    if any(sep in name for sep in ('/', '\\')):
        return False
    if ':' in name:  # NTFS 备用数据流 / 盘符
        return False
    return not _has_reserved_segment(name)


def validate_output_dir(output_dir: Optional[str],
                        allowed_root: Optional[str] = None,
                        *,
                        allow_unc: bool = False) -> Optional[str]:
    """校验并规范化输出目录

    拒绝包含 ``..`` 的路径（防目录穿越）；Windows 上先归一化分隔符再按段检查；
    POSIX 上反斜杠是合法文件名字符，不能反向归一。可选约束：

    Args:
        output_dir: 待校验目录
        allowed_root: 允许根目录；给出时要求解析后的目录位于该根之内
        allow_unc: 是否允许 UNC 网络路径（默认拒绝，防被篡改的配置指向任意共享）

    Returns:
        Optional[str]: 规范化（realpath）后的目录；非法时返回 None
    """
    text = _as_path_text(output_dir)
    if not text:
        return None
    try:
        # Windows 上 '/' 与 '\\' 等价，先统一再按段检查 '..'；POSIX 只按原生分隔符切分
        normalized = text.replace('/', os.sep)
        if '..' in normalized.split(os.sep):
            logger.warning(f"路径包含 '..'，已拒绝: {output_dir}")
            return None
        if _is_unc_path(text) and not allow_unc:
            logger.warning(f"不接受 UNC 网络路径作为输出目录: {output_dir}")
            return None
        if _has_reserved_segment(text):
            logger.warning(f"输出目录包含 Windows 保留设备名，已拒绝: {output_dir}")
            return None
        resolved = Path(text).resolve()
        resolved_str = str(resolved)
        if os.path.exists(resolved_str):
            # realpath 展开符号链接（Windows 上同时展开 8.3 短名）
            real_path = os.path.realpath(resolved_str)
            if os.path.exists(real_path):
                resolved = Path(real_path)
        if allowed_root:
            root = validate_output_dir(allowed_root, allow_unc=allow_unc)
            if root is None or not _is_within_root(str(resolved), root):
                logger.warning(f"输出目录不在允许范围内: {output_dir}")
                return None
        return str(resolved)
    except (OSError, ValueError) as e:
        logger.error(f"无效路径: {e}")
        return None


def validate_output_path(output_file: Optional[str],
                         allowed_root: Optional[str] = None,
                         *,
                         allow_unc: bool = False) -> Optional[str]:
    """校验并规范化输出文件路径

    拒绝 ``..`` 段、UNC 网络路径（默认）、Windows 保留设备名与非法文件名；
    给出 ``allowed_root`` 时要求输出文件所在目录位于该根内（通常来自
    ``validate_output_dir(opts.output_dir)`` 的返回值）。

    Returns:
        Optional[str]: 规范化后的绝对路径；非法时返回 None
    """
    text = _as_path_text(output_file)
    if not text or not text.strip():
        return None
    text = text.strip()
    try:
        normalized = text.replace('/', os.sep)
        if '..' in normalized.split(os.sep):
            logger.warning(f"输出路径包含 '..'，已拒绝: {output_file}")
            return None
        if _is_unc_path(text) and not allow_unc:
            logger.warning(f"不接受 UNC 网络路径作为输出文件: {output_file}")
            return None
        if _has_reserved_segment(text):
            logger.warning(f"输出路径包含 Windows 保留设备名，已拒绝: {output_file}")
            return None
        absolute = os.path.abspath(text)
        name = os.path.basename(absolute.rstrip('\\/'))
        if not validate_output_filename(name):
            logger.warning(f"输出文件名非法，已拒绝: {output_file}")
            return None
        if allowed_root:
            root = validate_output_dir(allowed_root, allow_unc=allow_unc)
            if root is None:
                return None
            if not _is_within_root(os.path.dirname(absolute), root):
                logger.warning(f"输出路径不在允许的输出目录内: {output_file}")
                return None
        return absolute
    except (OSError, ValueError) as e:
        logger.error(f"无效输出路径: {e}")
        return None


SIZE_PRESETS = {'4k': (3840, 2160), '2k': (2560, 1440), '1080p': (1920, 1080), '720p': (1280, 720), '480p': (854, 480)}

_SIZE_RE = re.compile(r'(\d+)[xX×](\d+)')


def _parse_dimension(text: str) -> Optional[int]:
    """解析单个尺寸值：必须为正整数且不超过上限"""
    try:
        value = int(text)
    except (TypeError, ValueError):
        return None
    if value <= 0 or value > MAX_SIZE_DIMENSION:
        return None
    return value


def parse_size(size_str: str) -> Tuple[Optional[int], Optional[int]]:
    """解析分辨率字符串（``1920x1080`` / 预设名 / 单边尺寸）

    使用 ``fullmatch`` 并要求尺寸在 1..MAX_SIZE_DIMENSION 内：
    ``"1920x1080junk"``、``"0x1080"``、``"999999"`` 一律返回 ``(None, None)``。
    """
    if not size_str or not isinstance(size_str, str):
        return None, None
    size_str = size_str.strip()
    match = _SIZE_RE.fullmatch(size_str)
    if match:
        width = _parse_dimension(match.group(1))
        height = _parse_dimension(match.group(2))
        if width is None or height is None:
            return None, None
        return width, height
    if size_str.lower() in SIZE_PRESETS:
        return SIZE_PRESETS[size_str.lower()]
    if size_str.isdigit():
        value = _parse_dimension(size_str)
        if value is not None:
            return value, None
    if size_str.startswith('x'):
        value = _parse_dimension(size_str[1:])
        if value is not None:
            return None, value
    return None, None
