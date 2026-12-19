"""程序级界面偏好（``history/settings.json``）。

与更新设置（``history/update.json``，由 :mod:`core.updater` 管理）分开存放：
这里只放**界面行为**偏好，避免把「托盘 / 窗口 / 预览」之类的偏好混进更新配置。

字段
----
* ``close_to_tray``：关闭窗口时缩小到系统托盘而不是退出程序，**默认开启**；
* ``close_tray_asked``：是否已经问过用户「缩小到托盘还是直接关闭」；
* ``motion_mode``：动画效果（``system`` 跟随系统 / ``on`` 始终开启 / ``off`` 关闭）；
* ``preview_quality``：剪辑页预览画质（``original`` / ``standard`` / ``smooth`` / ``smart``）；
* ``proxy_cache_mode``：720p 预览代理缓存策略（``lru`` 持久 LRU / ``off`` 不缓存）；
* ``default_output_dir``：默认输出目录（空字符串 = 与源文件同目录）；
* ``history_limit``：历史记录保留上限（5–200，默认 20）；
* ``hardware_acceleration``：是否启用 GPU 硬件编码（默认开启；检测不到可用
  GPU 时自动回退 CPU，关闭后所有页面统一使用 CPU 编码）。
* 自定义背景：``background_enabled`` / ``background_image`` /
  ``background_opacity``（0–100）/ ``background_blur``（0–30 px）/
  ``background_dim``（0–80，向背景叠主题底色）/ ``background_fit``
  （``cover`` / ``contain`` / ``stretch``）。

最小化行为不受影响（就是普通最小化）。写入策略与
:class:`core.updater.UpdateSettings` 一致：同目录临时文件 + ``os.replace``
原子替换；不可写时只告警，不影响程序运行。
"""
import json
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, Optional

from core import paths
from core.atomic import atomic_write_text

logger = logging.getLogger('MediaConverter')

#: 动画效果档位（与 ``gui.anim.set_motion_enabled`` 对应）
MOTION_MODES = ('system', 'on', 'off')
#: 预览画质档位（值必须与 ``core.preview_quality`` 保持一致）
PREVIEW_QUALITIES = ('original', 'standard', 'smooth', 'smart')
#: 预览代理缓存策略
PROXY_CACHE_MODES = ('lru', 'off')
#: 历史记录保留上限的合法范围 / 默认值
MIN_HISTORY_LIMIT = 5
MAX_HISTORY_LIMIT = 200
DEFAULT_HISTORY_LIMIT = 20
#: 自定义背景的合法范围 / 默认值
BACKGROUND_FITS = ('cover', 'contain', 'stretch')
DEFAULT_BACKGROUND_OPACITY = 35
DEFAULT_BACKGROUND_BLUR = 0
DEFAULT_BACKGROUND_DIM = 20
DEFAULT_BACKGROUND_FIT = 'cover'
MIN_BACKGROUND_OPACITY = 0
MAX_BACKGROUND_OPACITY = 100
MIN_BACKGROUND_BLUR = 0
MAX_BACKGROUND_BLUR = 30
MIN_BACKGROUND_DIM = 0
MAX_BACKGROUND_DIM = 80


def settings_path() -> Path:
    """界面偏好文件位置（程序目录内的 ``history/``，不可写时回落用户数据目录）。"""
    return paths.history_dir() / 'settings.json'


def _as_bool(value: object, default: bool) -> bool:
    return value if isinstance(value, bool) else default


def _as_choice(value: object, choices, default: str) -> str:
    return value if isinstance(value, str) and value in choices else default


def _as_text(value: object, default: str = '') -> str:
    return value.strip() if isinstance(value, str) else default


def _as_history_limit(value: object, default: int = DEFAULT_HISTORY_LIMIT) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return max(MIN_HISTORY_LIMIT, min(MAX_HISTORY_LIMIT, number))


def _as_clamped_int(value: object, default: int, low: int, high: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return max(low, min(high, number))


@dataclass
class AppSettings:
    """界面偏好（GUI 专用；TUI 不读该文件）。

    Args:
        close_to_tray: 关闭窗口时缩小到系统托盘（默认 True）
        close_tray_asked: 是否已经询问过「缩小到托盘 / 直接关闭」
        motion_mode: 动画效果档位（``system`` / ``on`` / ``off``）
        preview_quality: 剪辑页预览画质档位
        proxy_cache_mode: 预览代理缓存策略（``lru`` / ``off``）
        default_output_dir: 默认输出目录（空串 = 与源文件同目录）
        history_limit: 历史记录保留上限
        hardware_acceleration: 是否启用 GPU 硬件编码（默认 True）
        background_*: 自定义背景图片、透明度、模糊、主题遮罩与填充方式
    """
    close_to_tray: bool = True
    close_tray_asked: bool = False
    motion_mode: str = 'system'
    preview_quality: str = 'smart'
    proxy_cache_mode: str = 'lru'
    default_output_dir: str = ''
    history_limit: int = DEFAULT_HISTORY_LIMIT
    hardware_acceleration: bool = True
    background_enabled: bool = False
    background_image: str = ''
    background_opacity: int = DEFAULT_BACKGROUND_OPACITY
    background_blur: int = DEFAULT_BACKGROUND_BLUR
    background_dim: int = DEFAULT_BACKGROUND_DIM
    background_fit: str = DEFAULT_BACKGROUND_FIT
    _path: Optional[Path] = field(default=None, repr=False, compare=False)

    # ── 序列化 ──
    @classmethod
    def load(cls, path: Optional[Path] = None) -> 'AppSettings':
        """从磁盘读取偏好；文件缺失 / 损坏 / 类型异常时回退默认值。"""
        target = Path(path) if path is not None else settings_path()
        data: Dict[str, object] = {}
        try:
            if target.is_file():
                raw = json.loads(target.read_text(encoding='utf-8'))
                if isinstance(raw, dict):
                    data = raw
        except (OSError, UnicodeDecodeError, json.JSONDecodeError, TypeError) as exc:
            logger.debug(f"界面设置读取失败，使用默认值: {exc}")
        if isinstance(data.get('close_to_tray'), bool):
            close_to_tray = bool(data['close_to_tray'])
        else:
            # 兼容本会话早期版本写下的 minimize_to_tray（未发布，做一次迁移）
            close_to_tray = _as_bool(data.get('minimize_to_tray'), True)
        return cls(
            close_to_tray=close_to_tray,
            close_tray_asked=_as_bool(data.get('close_tray_asked'), False),
            motion_mode=_as_choice(data.get('motion_mode'), MOTION_MODES, 'system'),
            preview_quality=_as_choice(
                data.get('preview_quality'), PREVIEW_QUALITIES, 'smart'),
            proxy_cache_mode=_as_choice(
                data.get('proxy_cache_mode'), PROXY_CACHE_MODES, 'lru'),
            default_output_dir=_as_text(data.get('default_output_dir')),
            history_limit=_as_history_limit(data.get('history_limit')),
            hardware_acceleration=_as_bool(
                data.get('hardware_acceleration'), True),
            background_enabled=_as_bool(data.get('background_enabled'), False),
            background_image=_as_text(data.get('background_image')),
            background_opacity=_as_clamped_int(
                data.get('background_opacity'), DEFAULT_BACKGROUND_OPACITY,
                MIN_BACKGROUND_OPACITY, MAX_BACKGROUND_OPACITY),
            background_blur=_as_clamped_int(
                data.get('background_blur'), DEFAULT_BACKGROUND_BLUR,
                MIN_BACKGROUND_BLUR, MAX_BACKGROUND_BLUR),
            background_dim=_as_clamped_int(
                data.get('background_dim'), DEFAULT_BACKGROUND_DIM,
                MIN_BACKGROUND_DIM, MAX_BACKGROUND_DIM),
            background_fit=_as_choice(
                data.get('background_fit'), BACKGROUND_FITS,
                DEFAULT_BACKGROUND_FIT),
            _path=target,
        )

    def to_dict(self) -> Dict[str, object]:
        return {
            'close_to_tray': self.close_to_tray,
            'close_tray_asked': self.close_tray_asked,
            'motion_mode': self.motion_mode,
            'preview_quality': self.preview_quality,
            'proxy_cache_mode': self.proxy_cache_mode,
            'default_output_dir': self.default_output_dir,
            'history_limit': self.history_limit,
            'hardware_acceleration': self.hardware_acceleration,
            'background_enabled': self.background_enabled,
            'background_image': self.background_image,
            'background_opacity': self.background_opacity,
            'background_blur': self.background_blur,
            'background_dim': self.background_dim,
            'background_fit': self.background_fit,
        }

    def save(self) -> None:
        """原子写入设置文件；不可写时只告警，不影响程序运行。"""
        target = self._path if self._path is not None else settings_path()
        try:
            atomic_write_text(
                target, json.dumps(self.to_dict(), ensure_ascii=False, indent=2))
            self._path = target
        except OSError as exc:
            logger.warning(f"界面设置保存失败: {exc}")

    # ── 行为 ──
    def set_close_to_tray(self, enabled: bool, remember: bool = True) -> None:
        """设置「关闭时缩小到托盘」；``remember`` 为真时一并记为「已询问过」。"""
        self.close_to_tray = bool(enabled)
        if remember:
            self.close_tray_asked = True
        self.save()

    def mark_close_tray_asked(self) -> None:
        """记下「已经问过用户」，后续关闭不再弹窗。"""
        if self.close_tray_asked:
            return
        self.close_tray_asked = True
        self.save()

    def set_motion_mode(self, mode: str) -> None:
        """设置动画效果档位（非法值回退 ``system``）并落盘。"""
        self.motion_mode = _as_choice(mode, MOTION_MODES, 'system')
        self.save()

    def set_preview_quality(self, quality: str) -> None:
        """设置预览画质档位（非法值回退 ``smart``）并落盘。"""
        self.preview_quality = _as_choice(quality, PREVIEW_QUALITIES, 'smart')
        self.save()

    def set_proxy_cache_mode(self, mode: str) -> None:
        """设置代理缓存策略（非法值回退 ``lru``）并落盘。"""
        self.proxy_cache_mode = _as_choice(mode, PROXY_CACHE_MODES, 'lru')
        self.save()

    def set_default_output_dir(self, directory: str) -> None:
        """设置默认输出目录（空串 / 非法值 = 与源文件同目录）并落盘。"""
        self.default_output_dir = _as_text(directory)
        self.save()

    def set_history_limit(self, limit: int) -> None:
        """设置历史记录保留上限（收敛到 5–200）并落盘。"""
        self.history_limit = _as_history_limit(limit)
        self.save()

    def set_hardware_acceleration(self, enabled: bool) -> None:
        """设置是否启用 GPU 硬件编码并落盘（GPU 不可用时运行时自动回退 CPU）。"""
        self.hardware_acceleration = bool(enabled)
        self.save()

    def set_background(self, *, enabled: Optional[bool] = None,
                       image: Optional[str] = None,
                       opacity: Optional[int] = None,
                       blur: Optional[int] = None,
                       dim: Optional[int] = None,
                       fit: Optional[str] = None) -> None:
        """更新自定义背景配置并落盘；非法 / 越界值按字段规则回退或收敛。"""
        if enabled is not None:
            self.background_enabled = bool(enabled)
        if image is not None:
            self.background_image = _as_text(image)
        if opacity is not None:
            self.background_opacity = _as_clamped_int(
                opacity, DEFAULT_BACKGROUND_OPACITY,
                MIN_BACKGROUND_OPACITY, MAX_BACKGROUND_OPACITY)
        if blur is not None:
            self.background_blur = _as_clamped_int(
                blur, DEFAULT_BACKGROUND_BLUR,
                MIN_BACKGROUND_BLUR, MAX_BACKGROUND_BLUR)
        if dim is not None:
            self.background_dim = _as_clamped_int(
                dim, DEFAULT_BACKGROUND_DIM,
                MIN_BACKGROUND_DIM, MAX_BACKGROUND_DIM)
        if fit is not None:
            self.background_fit = _as_choice(
                fit, BACKGROUND_FITS, DEFAULT_BACKGROUND_FIT)
        self.save()
