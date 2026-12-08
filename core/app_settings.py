"""程序级界面偏好（``history/settings.json``）。

与更新设置（``history/update.json``，由 :mod:`core.updater` 管理）分开存放：
这里只放**界面行为**开关，避免把「托盘 / 窗口」之类的偏好混进更新配置。

目前两项（都关于「点窗口 × 时的行为」）：

* ``close_to_tray``：关闭窗口时缩小到系统托盘而不是退出程序，**默认开启**，
  可在「关于」对话框中关闭；
* ``close_tray_asked``：是否已经问过用户「缩小到托盘还是直接关闭」。第一次点 ×
  时弹窗询问，勾选「记住我的选择」后不再询问。

最小化行为不受影响（就是普通最小化）。

写入策略与 :class:`core.updater.UpdateSettings` 一致：同目录临时文件 +
``os.replace`` 原子替换；不可写时只告警，不影响程序运行。
"""
import json
import logging
import os
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, Optional

from core import paths

logger = logging.getLogger('MediaConverter')


def settings_path() -> Path:
    """界面偏好文件位置（程序目录内的 ``history/``，不可写时回落用户数据目录）。"""
    return paths.history_dir() / 'settings.json'


def _as_bool(value: object, default: bool) -> bool:
    return value if isinstance(value, bool) else default


@dataclass
class AppSettings:
    """界面偏好（GUI 专用；TUI 不读该文件）。

    Args:
        close_to_tray: 关闭窗口时缩小到系统托盘（默认 True）
        close_tray_asked: 是否已经询问过「缩小到托盘 / 直接关闭」
    """
    close_to_tray: bool = True
    close_tray_asked: bool = False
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
            _path=target,
        )

    def to_dict(self) -> Dict[str, object]:
        return {
            'close_to_tray': self.close_to_tray,
            'close_tray_asked': self.close_tray_asked,
        }

    def save(self) -> None:
        """原子写入设置文件；不可写时只告警，不影响程序运行。"""
        target = self._path if self._path is not None else settings_path()
        temp_name = ''
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            fd, temp_name = tempfile.mkstemp(
                prefix='settings.', suffix='.tmp', dir=str(target.parent))
            with os.fdopen(fd, 'w', encoding='utf-8') as handle:
                json.dump(self.to_dict(), handle, ensure_ascii=False, indent=2)
            os.replace(temp_name, target)
            self._path = target
        except OSError as exc:
            logger.warning(f"界面设置保存失败: {exc}")
            if temp_name:
                try:
                    os.unlink(temp_name)
                except OSError:
                    pass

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
