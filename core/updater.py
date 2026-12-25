"""GitHub Release 更新检查 / 更新包下载 / 安装版与便携版更新启动。

设计约定
--------
* core 层纯业务：**不** import Qt / textual。网络访问集中在
  :func:`_http_get_json` 与 :func:`_open_stream` 两个函数，便于测试 mock；
  GUI / TUI 只负责把结果渲染成各自的界面。
* 版本号唯一来源是 ``core.constants.APP_VERSION``，本模块只负责比较与解析。
* 所有下载物、更新脚本、解压暂存目录都落在程序目录内（``core.paths.tmp_dir()``），
  不写系统 ``%TEMP%``（项目硬约束）。
* 更新形态按「构建类型」区分：
  - **安装版**（Inno Setup 安装，程序目录内有 ``unins*.exe``）：下载同名
    ``*-setup.exe``，退出后由更新脚本**拉起可见的安装向导**，由用户完成安装；
  - **便携版**（解压 zip 运行）：下载 ``*.zip``，由生成的 PowerShell 更新器
    在**可见进度窗口**中等待主进程退出后逐文件解压覆盖（保留 ``history/``
    与 ``tmp/``），再重启程序；
  - **源码运行**（未冻结）：不替换文件，只提供 Release 页面。
* 自动检查默认开启，**每天第一次启动检查一次**（距上次尝试满 6 小时才再检查，
  不做 24 小时节流；``last_check`` 只用于「关于」界面展示上次成功检查时间）。
  用户偏好持久化在 ``history/update.json``，GUI 与 TUI 共用同一份设置。
* **平台降级**：更新器脚本是 PowerShell，应用内自动更新仅在 Windows 可用。
  Linux / macOS 上 ``should_auto_check()`` 恒为 False（不发网络请求）、更新包
  选择返回 None、``build_update_script()`` / ``apply_update()`` 抛
  :class:`UpdateError` 且**不会**生成 ``.ps1`` 或启动 ``powershell.exe``；
  UI 只提示用户手动下载 Release 包。手动「检查更新」在所有平台仍然可用。
"""

import hashlib
import html
import http.client
import json
import logging
import os
import re
import subprocess  # noqa: F401  测试以 patch.object(updater.subprocess, 'Popen') 为 patch 点
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, Optional, Tuple
from xml.etree import ElementTree

from core import paths, platform_compat as pc
from core.atomic import atomic_write_text, read_json_limited
from core.constants import (
    APP_RELEASES_URL, APP_REPO_NAME, APP_REPO_OWNER, APP_VERSION,
)

# 更新器脚本（PowerShell 模板 / 渲染 / 生成 / 执行）已拆到 core.updater_script；
# 这里 re-export，保持既有引用与测试 patch 点不变。
from .updater_script import (  # noqa: F401  (re-export，保持既有引用与测试 patch 点不变)
    build_update_script,
    apply_update,
    _render_script,
    _ps_quote,
    _UPDATE_SCRIPT_TEMPLATE,
    _INSTALLER_BODY,
    _PORTABLE_BODY,
)


logger = logging.getLogger('MediaConverter')

REPO = f'{APP_REPO_OWNER}/{APP_REPO_NAME}'
LATEST_RELEASE_API = f'https://api.github.com/repos/{REPO}/releases/latest'
#: Release Atom 源：不消耗 GitHub API 配额（未登录时每小时仅 60 次），
#: 在 API 被限流 / 网络屏蔽时作为降级来源，只能拿到版本号、发布时间与说明。
RELEASES_FEED_URL = f'https://github.com/{REPO}/releases.atom'
DOWNLOAD_CHUNK_SIZE = 64 * 1024
USER_AGENT = f'MediaConverter/{APP_VERSION}'
#: 被 GitHub 限流后暂停自动检查的时长（秒）；未登录配额按小时重置
RATE_LIMIT_BACKOFF = 30 * 60
#: 自动检查更新的最小间隔（6 小时）：每天第一次启动会检查，之后 6 小时内
#: 再启动不重复请求（缓解未登录 GitHub API 的 60 次/小时配额）
AUTO_CHECK_INTERVAL = 6 * 3600

_RATE_LIMIT_MESSAGE = (
    'GitHub API 请求受限或过于频繁'
    '（未登录时每小时约 60 次，多人共用网络更容易触发），请稍后再试'
)

_VERSION_RE = re.compile(r'[vV]?(\d+(?:\.\d+)*)')

#: 更新包大小上限（1 GiB）：``auto_download`` 默认开启，慢而不断的连接不能无限写盘
MAX_UPDATE_BYTES = 1024 ** 3
#: 单次下载的整体时限（秒）：单次 socket 超时管不住「缓慢但持续」的连接
MAX_DOWNLOAD_SECONDS = 30 * 60
#: 元数据响应（Release JSON / Atom 源 / SHA256SUMS）读取上限（字节）
MAX_META_BYTES = 2 * 1024 * 1024
#: Release Atom 源读取上限（字节）
MAX_FEED_BYTES = 4 * 1024 * 1024
#: 受信任的 GitHub 主机（HTTPS only）：更新检查 / 下载 / 打开页面只允许这些主机。
#: 另接受 ``*.githubusercontent.com`` 子域（GitHub 资产 CDN）。
TRUSTED_UPDATE_HOSTS = frozenset({
    'github.com',
    'api.github.com',
    'objects.githubusercontent.com',
    'release-assets.githubusercontent.com',
    'raw.githubusercontent.com',
    'codeload.github.com',
})


class UpdateCancelled(Exception):
    """用户取消了更新包下载。"""


class UpdateError(Exception):
    """更新流程中的可预期错误（消息可直接展示给用户）。"""


# ══════════════════════════════════════════════════════════
#  平台能力（GUI / TUI / 测试统一以这里的函数为准）
# ══════════════════════════════════════════════════════════
#: 非 Windows 平台给用户的手动更新提示（UI 与异常消息共用）
MANUAL_UPDATE_HINT = '当前平台请手动下载更新包'

#: 非 Windows 平台尝试应用内自动更新时的错误消息
AUTO_UPDATE_UNSUPPORTED_MESSAGE = '自动更新仅支持 Windows，请手动下载'

#: 平台标识 → 展示名（更新提示文案用）
_PLATFORM_DISPLAY_NAMES = {
    pc.PLATFORM_WINDOWS: 'Windows',
    pc.PLATFORM_MACOS: 'macOS',
    pc.PLATFORM_LINUX: 'Linux',
    pc.PLATFORM_OTHER: '当前系统',
}


def auto_update_supported() -> bool:
    """当前平台是否支持应用内自动更新（下载 + 安装 / 覆盖 + 重启）。

    更新器是 PowerShell 脚本，目前仅 Windows 实现；Linux / macOS 只提示
    用户手动从 Release 页面下载。GUI、TUI 与测试统一调用本函数（而不是
    直接读 ``platform_compat.IS_WINDOWS``），便于在测试里 patch
    ``core.updater.auto_update_supported``。
    """
    return bool(pc.auto_update_supported())


def platform_display_name() -> str:
    """当前平台的展示名（如 ``Linux``），用于更新提示文案。"""
    return _PLATFORM_DISPLAY_NAMES.get(pc.current_platform(), '当前系统')


# ══════════════════════════════════════════════════════════
#  版本比较
# ══════════════════════════════════════════════════════════
def parse_version(text: object) -> Tuple[int, ...]:
    """把 ``v5.6.1`` / ``5.6.1`` / ``MediaConverter v5.6.1`` 解析成数字元组。

    Returns:
        Tuple[int, ...]: 形如 ``(5, 6, 1)``；无法解析时返回空元组。
    """
    if text is None:
        return ()
    match = _VERSION_RE.search(str(text))
    if not match:
        return ()
    try:
        return tuple(int(part) for part in match.group(1).split('.'))
    except ValueError:
        return ()


def normalize_version(version: object) -> str:
    """规范化版本号：去掉 ``v`` 前缀与附加信息，返回 ``5.6.1`` 形式。"""
    parts = parse_version(version)
    return '.'.join(str(part) for part in parts) if parts else ''


def compare_versions(left: object, right: object) -> int:
    """比较两个版本号，返回 -1 / 0 / 1（按数字段逐段比较，缺位补 0）。"""
    left_parts = parse_version(left)
    right_parts = parse_version(right)
    if not left_parts or not right_parts:
        raise ValueError(f'无法比较版本号: {left!r} / {right!r}')
    length = max(len(left_parts), len(right_parts))
    left_pad = left_parts + (0,) * (length - len(left_parts))
    right_pad = right_parts + (0,) * (length - len(right_parts))
    return (left_pad > right_pad) - (left_pad < right_pad)


def is_newer(candidate: object, current: object) -> bool:
    """``candidate`` 是否比 ``current`` 新；任一版本号非法时返回 False。"""
    try:
        return compare_versions(candidate, current) > 0
    except ValueError:
        return False


# ══════════════════════════════════════════════════════════
#  数据结构
# ══════════════════════════════════════════════════════════
@dataclass(frozen=True)
class ReleaseAsset:
    """GitHub Release 中的一个附件。

    ``digest`` 是 GitHub Release API 从 2025 年起返回的资产摘要，
    形如 ``sha256:<64 位 hex>``；老 Release 可能为空，此时改用同 Release 的
    ``SHA256SUMS*`` 附件取校验值（见 :func:`resolve_expected_sha256`）。
    """
    name: str
    url: str
    size: int = 0
    content_type: str = ''
    digest: str = ''


@dataclass(frozen=True)
class ReleaseInfo:
    """解析后的最新 Release 信息。"""
    version: str
    tag: str
    title: str
    notes: str
    page_url: str
    published_at: str
    assets: Tuple[ReleaseAsset, ...] = ()


@dataclass(frozen=True)
class UpdateCheckResult:
    """一次更新检查的结果（失败也通过该结构返回，不抛异常给 UI）。

    ``rate_limited`` 表示失败原因是 GitHub API 限流（HTTP 403 / 429）：
    UI 据此调用 :meth:`UpdateSettings.defer_auto_check` 暂停一段时间的自动检查，
    避免每次启动都撞在同一堵墙上。
    """
    ok: bool
    current_version: str = APP_VERSION
    latest: Optional[ReleaseInfo] = None
    error: str = ''
    rate_limited: bool = False

    @property
    def update_available(self) -> bool:
        """最新版本是否比当前版本新。"""
        return bool(
            self.ok and self.latest is not None
            and is_newer(self.latest.version, self.current_version)
        )

    @property
    def latest_version(self) -> str:
        return self.latest.version if self.latest is not None else ''

    @property
    def page_url(self) -> str:
        """Release 页面地址（解析失败时回退到 releases 列表页）。"""
        return (self.latest.page_url if self.latest is not None else '') or APP_RELEASES_URL


@dataclass(frozen=True)
class BuildInfo:
    """当前程序的构建形态（决定下载 setup.exe 还是 zip、以及如何安装）。"""
    ui: str = 'gui'                  # 'gui' / 'tui'
    variant: str = 'source'          # 'full' / 'slim' / 'source'
    frozen: bool = False
    installed: bool = False
    program_dir: Path = field(default_factory=paths.program_dir)
    exe_path: Optional[Path] = None

    @property
    def is_source(self) -> bool:
        """源码运行（未打包）：不支持自动替换文件。"""
        return not self.frozen or self.variant == 'source'

    @property
    def package_extension(self) -> str:
        """更新包扩展名：安装版 ``.exe`` / 便携版 ``.zip`` / 源码或非 Windows 空串。

        非 Windows 平台没有可用的应用内更新包（更新器只支持 Windows），
        因此返回空串，由 UI 引导用户手动下载。
        """
        if self.is_source or not auto_update_supported():
            return ''
        return '.exe' if self.installed else '.zip'


# ══════════════════════════════════════════════════════════
#  构建形态探测
# ══════════════════════════════════════════════════════════
def _has_bundled_ffmpeg(program_dir: Path) -> bool:
    """Full 版会把 FFmpeg 放进 PyInstaller 的 ``_internal``（= sys._MEIPASS）。

    文件名按平台补全：Windows 为 ``ffmpeg.exe``，Linux / macOS 为 ``ffmpeg``
    （无后缀），否则 Full 版会被误判成 Slim。
    """
    roots = []
    meipass = getattr(sys, '_MEIPASS', '')
    if meipass:
        roots.append(Path(meipass))
    roots.append(Path(program_dir))
    for root in roots:
        for candidate in (root / pc.FFMPEG_EXE, root / 'ffmpeg' / pc.FFMPEG_EXE):
            try:
                if candidate.is_file():
                    return True
            except OSError:
                continue
    return False


def _looks_installed(program_dir: Path) -> bool:
    """安装版目录里有 Inno Setup 生成的卸载程序（``unins*.exe``）。

    该判定只对 Windows 有意义：Linux / macOS 没有 Inno Setup，直接返回
    False，避免把便携版误判成安装版（否则会去下载 Windows 的 setup.exe）。
    """
    if not pc.is_windows():
        return False
    try:
        return any(program_dir.glob('unins*.exe'))
    except OSError:
        return False


def detect_build_info(
    ui: str = 'gui',
    program_dir: Optional[Path] = None,
    executable: Optional[Path] = None,
) -> BuildInfo:
    """探测当前构建形态（可注入目录便于测试）。

    Args:
        ui: ``gui`` / ``tui``
        program_dir: 覆盖程序目录（默认 ``core.paths.program_dir()``）
        executable: 覆盖主程序路径

    Note:
        非 Windows 平台的 ``installed`` 恒为 False（按便携版处理），
        因为安装版判定依赖 Inno Setup 的 ``unins*.exe``。
    """
    frozen = bool(getattr(sys, 'frozen', False))
    app_dir = Path(program_dir) if program_dir is not None else paths.program_dir()
    exe_path = Path(executable) if executable is not None else (
        Path(sys.executable) if frozen else None
    )
    normalized_ui = 'tui' if ui == 'tui' else 'gui'
    if not frozen:
        return BuildInfo(
            ui=normalized_ui, variant='source', frozen=False, installed=False,
            program_dir=app_dir, exe_path=exe_path,
        )
    variant = 'full' if _has_bundled_ffmpeg(app_dir) else 'slim'
    return BuildInfo(
        ui=normalized_ui,
        variant=variant,
        frozen=True,
        installed=_looks_installed(app_dir),
        program_dir=app_dir,
        exe_path=exe_path,
    )


# ══════════════════════════════════════════════════════════
#  更新设置（history/update.json，GUI 与 TUI 共用）
# ══════════════════════════════════════════════════════════
def settings_path() -> Path:
    """更新设置文件位置（程序目录内，随历史记录一起存放）。"""
    return paths.history_dir() / 'update.json'


def should_auto_check(settings: 'UpdateSettings') -> bool:
    """是否允许本次启动自动检查更新：平台支持 + 设置开关 + 测试环境变量闸门。

    **每天第一次启动检查一次**：距上次尝试满 6 小时（:data:`AUTO_CHECK_INTERVAL`）
    才再检查；``last_check`` 只用于「关于」界面展示上次成功检查时间。非 Windows
    平台恒为 False（不发任何网络请求）；手动检查不受影响。环境变量
    ``MEDIACONVERTER_NO_UPDATE_CHECK=1`` 会关闭自动检查（测试 / CI 用）。
    """
    if os.environ.get('MEDIACONVERTER_NO_UPDATE_CHECK', '').strip().lower() in (
            '1', 'true', 'yes', 'on'):
        return False
    return settings.should_auto_check()


def _as_bool(value: object, default: bool) -> bool:
    return value if isinstance(value, bool) else default


def _as_float(value: object) -> float:
    try:
        return float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError, OverflowError):
        # OverflowError：JSON 里可以出现任意大的整数（如 10**400），
        # float() 转换会溢出；统一按「无法解析」处理，不向 UI 抛异常。
        return 0.0


def _as_str(value: object) -> str:
    return value if isinstance(value, str) else ''


@dataclass
class UpdateSettings:
    """更新相关用户偏好。

    ``auto_check`` 默认开启；``auto_download`` 默认开启（发现新版本即后台下载）；
    ``browser_on_update`` 开启时「立即更新」改为用浏览器打开下载页；
    ``ignored_version`` 记录「不再提醒」选择的版本号；
    ``downloaded_sha256`` 记录已下载更新包的 SHA256，复用缓存前必须复核；
    ``last_attempt`` 记录上一次**尝试**检查的时间（成功失败都写，用于 6 小时
    节流）；``last_check`` 只记录成功的那次（「关于」界面展示用）；
    ``check_backoff_until`` 是 GitHub 限流后的自动检查暂停截止时间戳。
    """
    auto_check: bool = True
    auto_download: bool = True
    browser_on_update: bool = False
    ignored_version: str = ''
    last_check: float = 0.0
    downloaded_version: str = ''
    downloaded_path: str = ''
    downloaded_sha256: str = ''
    last_attempt: float = 0.0
    check_backoff_until: float = 0.0
    _path: Optional[Path] = field(default=None, repr=False, compare=False)

    # ── 序列化 ──
    @classmethod
    def load(cls, path: Optional[Path] = None) -> 'UpdateSettings':
        """从磁盘读取设置；文件缺失 / 损坏 / 类型异常时回退默认值。"""
        target = Path(path) if path is not None else settings_path()
        data: Dict[str, object] = {}
        try:
            if target.is_file():
                raw = read_json_limited(target)
                if isinstance(raw, dict):
                    data = raw
        except (OSError, ValueError, TypeError) as exc:
            logger.debug(f"更新设置读取失败，使用默认值: {exc}")
        return cls(
            auto_check=_as_bool(data.get('auto_check'), True),
            auto_download=_as_bool(data.get('auto_download'), True),
            browser_on_update=_as_bool(data.get('browser_on_update'), False),
            ignored_version=_as_str(data.get('ignored_version')),
            last_check=_as_float(data.get('last_check')),
            downloaded_version=_as_str(data.get('downloaded_version')),
            downloaded_path=_as_str(data.get('downloaded_path')),
            downloaded_sha256=_as_str(data.get('downloaded_sha256')),
            last_attempt=_as_float(data.get('last_attempt')),
            check_backoff_until=_as_float(data.get('check_backoff_until')),
            _path=target,
        )

    def to_dict(self) -> Dict[str, object]:
        return {
            'auto_check': self.auto_check,
            'auto_download': self.auto_download,
            'browser_on_update': self.browser_on_update,
            'ignored_version': self.ignored_version,
            'last_check': self.last_check,
            'downloaded_version': self.downloaded_version,
            'downloaded_path': self.downloaded_path,
            'downloaded_sha256': self.downloaded_sha256,
            'last_attempt': self.last_attempt,
            'check_backoff_until': self.check_backoff_until,
        }

    def save(self) -> None:
        """原子写入设置文件；不可写时只告警，不影响程序运行。"""
        target = self._path if self._path is not None else settings_path()
        try:
            atomic_write_text(
                target, json.dumps(self.to_dict(), ensure_ascii=False, indent=2))
            self._path = target
        except (OSError, UnicodeError) as exc:
            # UnicodeError：字段里可能混入孤立代理字符（合法 JSON 的 "\ud800"），
            # 写盘时编码失败；与 app_settings 保持一致，只告警不影响运行。
            logger.warning(f"更新设置保存失败: {exc}")

    # ── 行为 ──
    def should_auto_check(self) -> bool:
        """本次启动是否自动检查更新：平台支持 + 开关 + 6 小时节流 + 限流退避。

        **每天第一次启动检查一次**：距上次尝试满 :data:`AUTO_CHECK_INTERVAL`
        （6 小时）才再检查，同一天内反复启动不会重复请求——既符合「一天一次」
        的预期，也避开未登录 GitHub API 每小时 60 次的配额。
        节流看的是 :attr:`last_attempt`（成功失败都记），``last_check`` 只用于
        「关于」界面展示上次成功检查时间。非 Windows 平台（Linux / macOS）恒为
        False，不发任何网络请求；用户仍可手动点「检查更新」。
        上一次被限流时（:meth:`defer_auto_check`）会在退避窗口内跳过。
        """
        if not auto_update_supported():
            return False
        if not self.auto_check or self.auto_check_deferred():
            return False
        last = max(float(self.last_attempt or 0.0), float(self.last_check or 0.0))
        if last > 0.0 and (time.time() - last) < AUTO_CHECK_INTERVAL:
            return False
        return True

    def auto_check_deferred(self) -> bool:
        """当前是否处于「限流退避」窗口内（窗口内不做自动检查）。"""
        return time.time() < float(self.check_backoff_until or 0.0)

    def defer_auto_check(self, seconds: float = RATE_LIMIT_BACKOFF) -> None:
        """被限流后暂停自动检查一段时间（手动检查不受影响）。"""
        self.check_backoff_until = time.time() + max(0.0, float(seconds))
        self.save()

    def clear_auto_check_backoff(self) -> None:
        """清除限流退避（检查成功或用户手动检查成功时调用）。"""
        if not self.check_backoff_until:
            return
        self.check_backoff_until = 0.0
        self.save()

    def mark_attempted(self, when: Optional[float] = None) -> None:
        """记录一次**尝试**检查（失败也记），用于 6 小时节流。"""
        self.last_attempt = time.time() if when is None else float(when)
        self.save()

    def mark_checked(self, when: Optional[float] = None) -> None:
        """记录一次**成功**检查（同时刷新节流时间并解除限流退避）。"""
        now = time.time() if when is None else float(when)
        self.last_check = now
        self.last_attempt = now
        # 检查成功说明 API 已恢复，顺手解除限流退避
        self.check_backoff_until = 0.0
        self.save()

    def ignore_version(self, version: object) -> None:
        """「不再提醒」：永久忽略该版本的更新提醒。"""
        self.ignored_version = normalize_version(version) or _as_str(version)
        self.save()

    def clear_ignored_version(self) -> None:
        """恢复某个被忽略版本的提醒。"""
        self.ignored_version = ''
        self.save()

    def is_ignored(self, version: object) -> bool:
        ignored = normalize_version(self.ignored_version)
        return bool(ignored) and ignored == normalize_version(version)

    def remember_download(self, version: object, path: object, sha256: str = '') -> None:
        """记录已下载的更新包及其 SHA256，避免重复下载并保证复用前可复核。

        ``sha256`` 为空时自动按文件内容计算；计算失败则记空串，
        该缓存条目在 :meth:`existing_download` 里会被拒绝并触发重新下载。
        """
        self.downloaded_version = normalize_version(version) or _as_str(version)
        self.downloaded_path = str(path)
        digest = normalize_sha256(sha256)
        if not digest:
            try:
                digest = file_sha256(Path(str(path)))
            except OSError:
                digest = ''
        self.downloaded_sha256 = digest
        self.save()

    def existing_download(self, version: object) -> Optional[Path]:
        """返回该版本已下载、仍存在**且哈希仍匹配**的更新包路径。

        命中缓存后会重新计算文件 SHA256 与下载时记录的指纹比对：
        不一致（例如 ``tmp/updates`` 被本地替换）或没有记录指纹（旧版设置文件）
        时清空该条目并返回 None，让调用方重新下载——绝不把未复核的文件交给安装器。
        """
        if not self.downloaded_version:
            return None
        if normalize_version(self.downloaded_version) != normalize_version(version):
            return None
        if not self.downloaded_path:
            return None
        candidate = Path(self.downloaded_path)
        try:
            if candidate.is_symlink():
                logger.warning("更新包缓存路径是符号链接，放弃复用并重新下载")
                self.forget_download()
                return None
            if not candidate.is_file():
                self.forget_download()
                return None
            expected = normalize_sha256(self.downloaded_sha256)
            if not expected:
                logger.warning("更新包缓存缺少 SHA256 记录，放弃复用并重新下载")
                self.forget_download()
                return None
            actual = file_sha256(candidate)
        except OSError as exc:
            # 读失败（权限 / 文件被占用 / 磁盘错误）同样清掉脏记录，
            # 否则每次启动都会重新尝试计算大文件哈希并再次失败。
            logger.warning(f"读取更新包缓存失败，清除缓存记录: {exc}")
            self.forget_download()
            return None
        if actual != expected:
            logger.warning("更新包缓存校验失败（文件已被改动），已删除并要求重新下载")
            if _within_updates_dir(candidate):
                _safe_unlink(candidate)
            self.forget_download()
            return None
        return candidate

    def forget_download(self) -> None:
        """清空已下载记录（版本 / 路径 / 指纹）。"""
        self.downloaded_version = ''
        self.downloaded_path = ''
        self.downloaded_sha256 = ''
        self.save()


# ══════════════════════════════════════════════════════════
#  GitHub 网络访问
# ══════════════════════════════════════════════════════════
def is_trusted_update_url(url: object) -> bool:
    """URL 是否为受信任的 GitHub HTTPS 地址（更新链的出口白名单）。

    只接受 ``https://`` + :data:`TRUSTED_UPDATE_HOSTS` 中的主机（或
    ``*.githubusercontent.com`` 子域）；拒绝 ``http:`` / ``file:`` / 带用户信息
    的地址，也不接受任意第三方主机。API / Atom 返回的资产地址、``SHA256SUMS``
    地址、Release 页面地址以及 ``open_url`` 都必须先通过本检查。
    """
    try:
        parts = urllib.parse.urlsplit(str(url or '').strip())
    except ValueError:
        return False
    if parts.scheme.lower() != 'https':
        return False
    if parts.username or parts.password:
        return False
    host = (parts.hostname or '').lower().rstrip('.')
    if not host:
        return False
    if host in TRUSTED_UPDATE_HOSTS:
        return True
    return host.endswith('.githubusercontent.com')


def _require_trusted_url(url: object, what: str = '更新地址') -> str:
    """校验 URL 属于受信任的 GitHub 域；不通过时抛 :class:`UpdateError`。"""
    text = str(url or '').strip()
    if not is_trusted_update_url(text):
        raise UpdateError(
            f'{what}不受信任（仅允许 GitHub 的 HTTPS 地址）：{text or "(空)"}')
    return text


class _TrustedRedirectHandler(urllib.request.HTTPRedirectHandler):
    """只允许重定向到受信任的 GitHub HTTPS 地址。

    urllib 默认跟随重定向且不限制协议：``https://github.com/...`` 可被
    重定向到 ``http://``（降级）或任意主机。这里在每一跳上重新做白名单校验，
    不通过就抛 :class:`urllib.error.URLError`，由调用方按网络错误处理。
    """

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not is_trusted_update_url(newurl):
            raise urllib.error.URLError(
                f'拒绝重定向到不受信任的地址：{newurl}')
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _urlopen(request: urllib.request.Request, timeout: float):
    """带出口白名单 / 重定向校验的 urlopen（所有网络请求共用）。"""
    opener = urllib.request.build_opener(_TrustedRedirectHandler())
    return opener.open(request, timeout=timeout)


def _read_limited(response, limit: int, what: str) -> bytes:
    """最多读取 ``limit`` 字节；超限抛 ``ValueError``（防元数据响应耗尽内存）。"""
    raw = response.read(int(limit) + 1)
    if len(raw) > int(limit):
        raise ValueError(f'{what}过大（超过 {int(limit)} 字节上限）')
    return raw


def _http_get_json(url: str, timeout: float) -> object:
    """请求 GitHub API 并解析 JSON（测试可整体 mock 本函数）。"""
    target = _require_trusted_url(url, '更新检查地址')
    request = urllib.request.Request(target, headers={
        'User-Agent': USER_AGENT,
        'Accept': 'application/vnd.github+json',
        'X-GitHub-Api-Version': '2022-11-28',
    })
    with _urlopen(request, timeout) as response:
        raw = _read_limited(response, MAX_META_BYTES, '更新检查响应')
    return json.loads(raw.decode('utf-8', errors='replace'))


def _http_get_text(url: str, timeout: float) -> str:
    """请求一个文本资源（Release Atom 源）；测试可整体 mock 本函数。"""
    target = _require_trusted_url(url, '更新检查地址')
    request = urllib.request.Request(target, headers={
        'User-Agent': USER_AGENT,
        'Accept': 'application/atom+xml, application/xml;q=0.9, */*;q=0.8',
    })
    with _urlopen(request, timeout) as response:
        raw = _read_limited(response, MAX_FEED_BYTES, 'Release Atom 源')
    return raw.decode('utf-8', errors='replace')


def _open_stream(url: str, timeout: float):
    """打开下载流（测试可整体 mock 本函数）。"""
    target = _require_trusted_url(url, '更新包下载地址')
    request = urllib.request.Request(target, headers={
        'User-Agent': USER_AGENT,
        'Accept': 'application/octet-stream',
    })
    return _urlopen(request, timeout)


# ══════════════════════════════════════════════════════════
#  更新包完整性校验（SHA256）
# ══════════════════════════════════════════════════════════
#: ``SHA256SUMS`` 类附件的文件名前缀（由 ``release.yml`` 生成并随 Release 上传）
SUMS_ASSET_PREFIX = 'sha256sums'

_SHA256_RE = re.compile(r'^(?:sha256:)?([0-9a-f]{64})$')


def normalize_sha256(value: object) -> str:
    """把 ``sha256:<hex>`` / ``<HEX>`` 规范化为 64 位小写 hex；非法值返回空串。"""
    match = _SHA256_RE.match(str(value or '').strip().lower())
    return match.group(1) if match else ''


def file_sha256(path: Path, chunk_size: int = 1024 * 1024) -> str:
    """计算文件的 SHA256（小写 hex）。

    Raises:
        OSError: 文件不存在 / 读取失败。
    """
    digest = hashlib.sha256()
    with open(path, 'rb') as handle:
        while True:
            chunk = handle.read(chunk_size)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _fetch_text(url: str, timeout: float) -> str:
    """下载一个小的文本附件（``SHA256SUMS``）；测试可通过 mock ``_open_stream`` 覆盖。"""
    target = _require_trusted_url(url, '校验文件地址')
    with _open_stream(target, timeout) as response:
        raw = _read_limited(response, MAX_META_BYTES, '校验文件')
    return raw.decode('utf-8', errors='replace')


def find_sums_asset(assets: Tuple[ReleaseAsset, ...]) -> Optional[ReleaseAsset]:
    """在 Release 附件里找 ``SHA256SUMS*`` 校验文件。"""
    for asset in assets:
        if asset.name.lower().startswith(SUMS_ASSET_PREFIX):
            return asset
    return None


def find_sums_assets(assets: Tuple[ReleaseAsset, ...]) -> Tuple[ReleaseAsset, ...]:
    """所有 ``SHA256SUMS*`` 附件（可能有多份，逐个尝试）"""
    return tuple(asset for asset in assets
                 if asset.name.lower().startswith(SUMS_ASSET_PREFIX))


def parse_sums(text: str) -> Dict[str, str]:
    """解析 ``<sha256>  <文件名>`` 文本，返回 ``{小写文件名: 小写 hex}``。

    兼容 ``sha256sum`` 的二进制标记（``*文件名``）与注释行；无法解析的行跳过。
    """
    table: Dict[str, str] = {}
    for line in str(text or '').splitlines():
        line = line.strip()
        if not line or line.startswith('#'):
            continue
        parts = line.split(None, 1)
        if len(parts) != 2:
            continue
        digest = normalize_sha256(parts[0])
        name = parts[1].strip().lstrip('*').strip()
        if not digest or not name:
            continue
        table[Path(name).name.lower()] = digest
    return table


def resolve_expected_sha256(
    assets: Tuple[ReleaseAsset, ...],
    asset: ReleaseAsset,
    timeout: float = 15.0,
) -> str:
    """解析某个更新包应有的 SHA256。

    取值优先级：

    1. 同一 Release 的 ``SHA256SUMS*`` 附件里对应文件名的条目（独立资产）；
    2. Release API 里该资产的 ``digest`` 字段（``sha256:<hex>``）。

    两者都存在时**交叉核对**：不一致直接拒绝安装（fail-closed）。优先
    ``SHA256SUMS`` 是为了让期望值来自另一条下载路径，而不是只依赖 API JSON
    里同源字段；但二者仍同属一个 Release，无法在没有签名 / 证书固定的前提下
    防住「发布者账号或仓库被攻破」——这是已文档化的残余风险。

    Raises:
        UpdateError: 两者都拿不到，或校验文件里没有这个文件名。
            **这是 fail-closed 设计**：没有可信校验值时不安装，而不是放行。
    """
    api_digest = normalize_sha256(getattr(asset, 'digest', ''))
    sums_digest = ''
    sums_reason = ''
    sums_assets = find_sums_assets(tuple(assets or ()))
    if sums_assets:
        wanted = Path(asset.name).name.lower()
        for sums_asset in sums_assets:
            try:
                table = parse_sums(_fetch_text(sums_asset.url, timeout))
            except (urllib.error.URLError, TimeoutError, OSError,
                    http.client.HTTPException, ValueError) as exc:
                sums_reason = str(exc)
                logger.debug("读取校验文件失败 %s: %s", sums_asset.name, exc)
                continue
            candidate = table.get(wanted, '')
            if candidate:
                sums_digest = candidate
                break
            sums_reason = f'校验文件里没有 {asset.name} 的 SHA256'
    if sums_digest:
        if api_digest and api_digest != sums_digest:
            logger.warning(
                "更新包校验值来源不一致: API digest=%s, SHA256SUMS=%s",
                api_digest, sums_digest)
            raise UpdateError('更新包校验值不一致（API 摘要与 SHA256SUMS 不符），已拒绝安装')
        return sums_digest
    if api_digest:
        return api_digest
    if sums_assets:
        raise UpdateError(sums_reason or f'校验文件里没有 {asset.name} 的 SHA256，已拒绝安装')
    raise UpdateError('该版本未提供更新包校验值（SHA256），已拒绝安装')


def parse_release(payload: object) -> ReleaseInfo:
    """把 GitHub Release API 响应解析成 :class:`ReleaseInfo`。

    Raises:
        ValueError: 响应不是对象或缺少可用版本号。
    """
    if not isinstance(payload, dict):
        raise ValueError('Release 数据格式异常')
    tag = str(payload.get('tag_name') or '')
    version = normalize_version(tag) or normalize_version(payload.get('name'))
    if not version:
        raise ValueError('Release 缺少版本号')
    assets = []
    raw_assets = payload.get('assets')
    if isinstance(raw_assets, list):
        for item in raw_assets:
            if not isinstance(item, dict):
                continue
            name = str(item.get('name') or '')
            url = str(item.get('browser_download_url') or '')
            if not name or not url:
                continue
            if not is_trusted_update_url(url):
                # 非 GitHub HTTPS 地址的附件不进入候选：即使响应被构造，
                # 也绝不把它当成可下载 / 可打开的更新包（fail-closed）。
                logger.warning("忽略不受信任的 Release 附件地址: %s (%s)", name, url)
                continue
            assets.append(ReleaseAsset(
                name=name,
                url=url,
                size=int(_as_float(item.get('size'))),
                content_type=str(item.get('content_type') or ''),
                digest=str(item.get('digest') or ''),
            ))
    raw_page = str(payload.get('html_url') or '')
    page_url = raw_page if is_trusted_update_url(raw_page) else APP_RELEASES_URL
    return ReleaseInfo(
        version=version,
        tag=tag or f'v{version}',
        title=str(payload.get('name') or payload.get('tag_name') or f'v{version}'),
        notes=str(payload.get('body') or ''),
        page_url=page_url,
        published_at=str(payload.get('published_at') or ''),
        assets=tuple(assets),
    )


_ATOM_NS = '{http://www.w3.org/2005/Atom}'
_HTML_TAG_RE = re.compile(r'<[^>]+>')
_HTML_BLOCK_RE = re.compile(r'<br\s*/?>|</p\s*>|</li\s*>|</h[1-6]\s*>', re.IGNORECASE)
_HTML_SPACE_RE = re.compile(r'[ \t\r\f\v]+')


def _html_to_text(raw: str) -> str:
    """把 Release 说明里的 HTML 粗转成纯文本（保留换行，去掉标签）。"""
    text = html.unescape(str(raw or ''))
    text = _HTML_BLOCK_RE.sub('\n', text)
    text = _HTML_TAG_RE.sub('', text)
    lines = [_HTML_SPACE_RE.sub(' ', line).strip() for line in text.splitlines()]
    return '\n'.join(line for line in lines if line)


def _feed_entry_segment(entry) -> str:
    """从 Atom entry 的 id 里取 tag 片段（``.../Repository/123/v5.6.5`` → ``v5.6.5``）"""
    raw_id = (entry.findtext(f'{_ATOM_NS}id') or '').strip()
    return raw_id.rstrip('/').rsplit('/', 1)[-1]


def _is_prerelease_tag(segment: str) -> bool:
    """``v5.6.5-beta.1`` 这类预发布标签：``releases/latest`` 不返回，Atom 里会有。"""
    cleaned = normalize_version(segment)
    if not cleaned:
        return True
    return str(segment or '').strip().lstrip('vV') != cleaned


def parse_release_feed(text: str) -> ReleaseInfo:
    """解析 GitHub ``releases.atom``，返回最新（版本号最高）的 Release。

    降级解析器：API 被限流时用，能拿到版本号 / 发布时间 / 说明 / Release 页面，
    但**拿不到附件列表**，因此 Windows 端会退化为「打开下载页」手动下载。

    Raises:
        ValueError: XML 非法或没有可用版本号。
    """
    raw_text = str(text or '')
    if len(raw_text.encode('utf-8', errors='replace')) > MAX_FEED_BYTES:
        raise ValueError('Release 源过大，已拒绝解析')
    lowered = raw_text.lower()
    if '<!doctype' in lowered or '<!entity' in lowered:
        # 拒绝 DOCTYPE / ENTITY 声明：ElementTree 不抗实体膨胀（billion laughs），
        # 且 Atom 源本身不需要 DTD；降级路径恰好只在网络异常时启用，必须收紧。
        raise ValueError('Release 源包含不允许的 DOCTYPE / ENTITY 声明')
    try:
        root = ElementTree.fromstring(raw_text)
    except ElementTree.ParseError as exc:
        raise ValueError(f'Release 源格式异常：{exc}') from exc

    best: Optional[ReleaseInfo] = None
    for entry in root.findall(f'{_ATOM_NS}entry'):
        segment = _feed_entry_segment(entry)
        if _is_prerelease_tag(segment):
            continue
        version = normalize_version(segment) or normalize_version(
            entry.findtext(f'{_ATOM_NS}title') or '')
        if not version:
            continue
        page_url = APP_RELEASES_URL
        for link in entry.findall(f'{_ATOM_NS}link'):
            href = str(link.get('href') or '')
            if (href and str(link.get('rel') or 'alternate') == 'alternate'
                    and is_trusted_update_url(href)):
                page_url = href
                break
        candidate = ReleaseInfo(
            version=version,
            tag=segment or f'v{version}',
            title=(entry.findtext(f'{_ATOM_NS}title') or f'v{version}').strip(),
            notes=_html_to_text(entry.findtext(f'{_ATOM_NS}content') or ''),
            page_url=page_url,
            published_at=(entry.findtext(f'{_ATOM_NS}updated') or '').strip(),
            assets=(),
        )
        if best is None:
            best = candidate
            continue
        try:
            if compare_versions(candidate.version, best.version) > 0:
                best = candidate
        except ValueError:
            continue
    if best is None:
        raise ValueError('Release 源里没有可用的版本号')
    return best


def _check_via_release_feed(
    current: str, timeout: float,
) -> Optional['UpdateCheckResult']:
    """用非 API 的 Release Atom 源做降级检查；失败返回 None。"""
    try:
        return UpdateCheckResult(
            True, current, latest=parse_release_feed(_http_get_text(RELEASES_FEED_URL, timeout)))
    except (urllib.error.URLError, TimeoutError, OSError, ValueError, UpdateError) as exc:
        logger.debug(f"Release Atom 源降级检查也失败: {exc}")
        return None


def check_for_update(
    current_version: Optional[str] = None,
    timeout: float = 15.0,
    api_url: Optional[str] = None,
    allow_feed_fallback: bool = True,
) -> UpdateCheckResult:
    """检查 GitHub 上的最新 Release。

    网络 / API / 解析错误都转换成 ``ok=False`` 的结果，不向 UI 抛异常。
    GitHub API 未登录时每小时只有约 60 次配额，被限流（403 / 429）或
    根本连不上 api.github.com 时，会改用不消耗配额的 Release Atom 源
    （``allow_feed_fallback=False`` 可关闭，测试用）。
    """
    current = str(current_version or APP_VERSION)
    try:
        payload = _http_get_json(api_url or LATEST_RELEASE_API, timeout)
        latest = parse_release(payload)
        return UpdateCheckResult(True, current, latest=latest)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            message = '仓库尚未发布任何 Release'
        elif exc.code in (403, 429):
            fallback = _check_via_release_feed(current, timeout) if allow_feed_fallback else None
            if fallback is not None:
                logger.info("GitHub API 请求受限，已改用 Release Atom 源完成检查")
                return fallback
            return UpdateCheckResult(False, current, error=_RATE_LIMIT_MESSAGE,
                                     rate_limited=True)
        else:
            message = f'GitHub 返回错误（HTTP {exc.code}）'
        return UpdateCheckResult(False, current, error=message)
    except (urllib.error.URLError, TimeoutError, OSError, http.client.HTTPException) as exc:
        fallback = _check_via_release_feed(current, timeout) if allow_feed_fallback else None
        if fallback is not None:
            logger.info("GitHub API 连接失败，已改用 Release Atom 源完成检查")
            return fallback
        reason = getattr(exc, 'reason', exc)
        return UpdateCheckResult(False, current, error=f'无法连接 GitHub：{reason}')
    except (ValueError, TypeError, KeyError, json.JSONDecodeError, UpdateError) as exc:
        return UpdateCheckResult(False, current, error=f'更新信息解析失败：{exc}')


# ══════════════════════════════════════════════════════════
#  更新包选择与下载
# ══════════════════════════════════════════════════════════
def expected_asset_name(version: object, build_info: BuildInfo) -> str:
    """按构建形态推导发布包名，例如 ``MediaConverter-v5.6.1-full-setup.exe``。

    * 源码运行 → 空串；
    * 非 Windows 平台 → 空串（发布物只有 Windows 的 ``*-setup.exe`` / ``*.zip``，
      不能拿来安装，UI 改为「打开 Release 页面」）；
    * 安装版 ``*-setup.exe``、便携版 ``*.zip``。
    """
    if build_info.is_source or not auto_update_supported():
        return ''
    prefix = 'MediaConverterTUI' if build_info.ui == 'tui' else 'MediaConverter'
    variant = build_info.variant if build_info.variant in ('full', 'slim') else 'full'
    if build_info.installed:
        return f'{prefix}-v{normalize_version(version)}-{variant}-setup.exe'
    return f'{prefix}-v{normalize_version(version)}-{variant}.zip'


def find_update_asset(
    assets: Tuple[ReleaseAsset, ...],
    version: object,
    build_info: BuildInfo,
) -> Optional[ReleaseAsset]:
    """从 Release 附件里挑出与当前构建形态匹配的更新包。

    非 Windows 平台直接返回 None：发布物是 Windows 的 setup.exe / zip，
    绝不把它们当作本平台可安装的更新包（UI 走「打开 Release 页面」）。
    """
    if not assets or build_info.is_source or not auto_update_supported():
        return None
    expected = expected_asset_name(version, build_info).lower()
    for asset in assets:
        if asset.name.lower() == expected:
            return asset
    # 容错：发布包版本号写法不完全一致时，按前缀 / 变体 / 扩展名匹配。
    # 但版本号必须与 latest 完全相同——忽略版本会把同 Release 里的旧资产
    # 当成更新包，造成"更新"后版本反而变旧。
    prefix = 'mediaconvertertui-v' if build_info.ui == 'tui' else 'mediaconverter-v'
    extension = '.exe' if build_info.installed else '.zip'
    variant = build_info.variant if build_info.variant in ('full', 'slim') else 'full'
    wanted = normalize_version(version)
    for asset in assets:
        name = asset.name.lower()
        if not name.startswith(prefix) or not name.endswith(extension):
            continue
        if normalize_version(asset.name) != wanted:
            continue
        if build_info.installed:
            if f'-{variant}-setup' not in name:
                continue
        elif f'-{variant}.' not in name:
            continue
        return asset
    return None


def update_asset_for(
    result: UpdateCheckResult,
    build_info: BuildInfo,
) -> Optional[ReleaseAsset]:
    """发现更新时返回匹配的更新包；无更新 / 无匹配包 / 非 Windows 时返回 None。"""
    if not result.update_available or result.latest is None:
        return None
    return find_update_asset(result.latest.assets, result.latest.version, build_info)


def updates_dir() -> Path:
    """程序内的更新缓存目录（``tmp/updates``，POSIX 下按 0700 创建）。"""
    directory = paths.tmp_dir() / 'updates'
    try:
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    except OSError:
        pass
    return directory


def _safe_unlink(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass


def _within_updates_dir(path: Path) -> bool:
    """路径是否位于更新缓存目录之内（防止被篡改的配置指向任意文件后误删）"""
    try:
        root = os.path.realpath(updates_dir())
        target = os.path.realpath(path)
        return os.path.commonpath([root, target]) == root
    except (OSError, ValueError):
        return False


def _content_length(response) -> int:
    """安全解析 ``Content-Length``；缺失 / 非数字 / 非正数一律按 0（未知）处理。

    畸形响应头不能让 ``ValueError`` 逃出 ``download_update`` 的异常契约。
    """
    try:
        raw = response.headers.get('Content-Length')
    except (AttributeError, TypeError):
        return 0
    if raw is None:
        return 0
    try:
        value = int(str(raw).strip())
    except (TypeError, ValueError):
        return 0
    return value if value > 0 else 0


def _declared_asset_size(asset: ReleaseAsset) -> int:
    """API 声明的资产大小；非法值按 0（未知）处理。"""
    try:
        value = int(asset.size or 0)
    except (TypeError, ValueError):
        return 0
    return value if value > 0 else 0


def download_update(
    asset: ReleaseAsset,
    dest_dir: Optional[Path] = None,
    timeout: float = 90.0,
    progress: Optional[Callable[[int, int], None]] = None,
    cancel: Optional[threading.Event] = None,
    expected_sha256: Optional[str] = None,
    assets: Optional[Tuple[ReleaseAsset, ...]] = None,
    max_bytes: Optional[int] = None,
    overall_timeout: Optional[float] = None,
) -> Path:
    """下载更新包到 ``tmp/updates``，**校验 SHA256 通过后**才落盘，返回本地路径。

    Args:
        asset: Release 附件
        dest_dir: 覆盖下载目录（测试用）
        timeout: 单次连接 / 读取超时（秒）
        progress: 进度回调 ``(已下载字节, 总字节)``；总字节未知时为 0
        cancel: 取消事件；置位后抛 :class:`UpdateCancelled`
        expected_sha256: 期望的 SHA256；为空时按
            :func:`resolve_expected_sha256` 从 ``SHA256SUMS`` 附件 / ``asset.digest`` 解析
        assets: 该 Release 的全部附件（解析 ``SHA256SUMS`` 用）；为空时只用 ``asset`` 自身
        max_bytes: 覆盖单包大小上限（默认 :data:`MAX_UPDATE_BYTES`）
        overall_timeout: 覆盖整体下载时限（秒，默认 :data:`MAX_DOWNLOAD_SECONDS`）

    Raises:
        UpdateCancelled: 用户取消
        UpdateError: 网络 / 磁盘 / 下载不完整 / **校验值缺失或 SHA256 不匹配**
            / 超过大小上限或整体时限 / 下载地址不受信任

    安全约定（fail-closed）：

    * 下载内容先写入同目录的**唯一临时文件**（``tempfile.mkstemp``，0600 +
      ``O_EXCL``；不再用可预测的 ``<name>.part``，避免被预置符号链接跟随），
      边写边算 SHA256；比对成功后才 ``os.replace`` 成正式文件，任何失败都会删除
      临时文件，绝不把未校验的字节留在缓存目录里；
    * 有硬大小上限（默认 1 GiB）与整体时限（默认 30 分钟）：``auto_download``
      默认开启，慢而不断的连接不能无限写盘；
    * 下载地址必须是受信任的 GitHub HTTPS 地址，重定向也逐跳校验（禁止降级到
      ``http:`` 或跳转到第三方主机）。
    """
    target_dir = Path(dest_dir) if dest_dir is not None else updates_dir()
    try:
        target_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    except OSError as exc:
        raise UpdateError(f'无法创建更新缓存目录：{exc}') from exc

    filename = Path(asset.name).name
    if (not filename or filename in ('.', '..')
            or any(ord(char) < 32 for char in filename)):
        raise UpdateError('更新包文件名无效')
    target = target_dir / filename
    if target.is_symlink():
        raise UpdateError('更新包目标路径是符号链接，已拒绝写入')
    if cancel is not None and cancel.is_set():
        raise UpdateCancelled()

    limit = MAX_UPDATE_BYTES if max_bytes is None else int(max_bytes)
    if limit <= 0:
        raise UpdateError('更新包大小上限无效')
    declared = _declared_asset_size(asset)
    if declared > limit:
        raise UpdateError(
            f'更新包过大（{declared} 字节，超过上限 {limit} 字节），已拒绝下载')
    overall = MAX_DOWNLOAD_SECONDS if overall_timeout is None else float(overall_timeout)
    deadline = time.monotonic() + max(0.0, overall)

    part_name: Optional[str] = None
    try:
        url = _require_trusted_url(asset.url, '更新包下载地址')
        with _open_stream(url, timeout) as response:
            total = _content_length(response) or declared
            if total > limit:
                raise UpdateError(
                    f'更新包过大（{total} 字节，超过上限 {limit} 字节），已拒绝下载')
            fd, part_name = tempfile.mkstemp(
                prefix=f'.{filename}.', suffix='.part', dir=str(target_dir))
            digest = hashlib.sha256()
            downloaded = 0
            with os.fdopen(fd, 'wb') as handle:
                while True:
                    if cancel is not None and cancel.is_set():
                        raise UpdateCancelled()
                    if time.monotonic() > deadline:
                        raise UpdateError(
                            f'下载超时（超过 {int(overall)} 秒），已中止下载')
                    chunk = response.read(DOWNLOAD_CHUNK_SIZE)
                    if not chunk:
                        break
                    handle.write(chunk)
                    digest.update(chunk)
                    downloaded += len(chunk)
                    if downloaded > limit:
                        raise UpdateError(
                            f'更新包超过大小上限（{limit} 字节），已中止下载')
                    if progress is not None:
                        try:
                            progress(downloaded, total)
                        except (RuntimeError, TypeError):
                            pass
        if downloaded <= 0:
            raise UpdateError('下载到的更新包为空')
        if total > 0 and downloaded != total:
            raise UpdateError(f'下载不完整（{downloaded}/{total} 字节）')
        # 重读已落盘的临时文件复核摘要：既校验传输内容，也覆盖「写入完成 →
        # os.replace」之间临时文件被同用户其它进程改动的窗口。
        actual = file_sha256(Path(part_name))
        if actual != digest.hexdigest():
            raise UpdateError('更新包临时文件在写入后被改动，已拒绝安装')
        if expected_sha256:
            expected = normalize_sha256(expected_sha256)
            if not expected:
                # 调用方给了显式校验值但格式非法：fail-closed，绝不悄悄回退到自动解析
                raise UpdateError('更新包校验值格式无效，已拒绝安装')
        else:
            expected = resolve_expected_sha256(
                tuple(assets) if assets else (asset,), asset,
                timeout=min(float(timeout or 15.0), 15.0))
        if actual != expected:
            logger.warning(f"更新包 SHA256 不匹配: 期望 {expected}，实际 {actual}")
            raise UpdateError('更新包校验失败（SHA256 不匹配），已拒绝安装')
        os.replace(part_name, target)
        part_name = None
        return target
    except UpdateCancelled:
        if part_name:
            _safe_unlink(Path(part_name))
        raise
    except UpdateError:
        if part_name:
            _safe_unlink(Path(part_name))
        raise
    except (urllib.error.URLError, TimeoutError, OSError,
            ValueError, http.client.HTTPException) as exc:
        if part_name:
            _safe_unlink(Path(part_name))
        raise UpdateError(f'下载失败：{exc}') from exc


# ══════════════════════════════════════════════════════════
#  小工具
# ══════════════════════════════════════════════════════════
def open_url(url: str) -> bool:
    """用系统默认浏览器打开链接；失败返回 False（不抛异常）。

    只允许受信任的 GitHub HTTPS 地址（防止被构造的 API / Atom 响应把任意 URL
    送进浏览器）；不安全地址直接拒绝并返回 False。
    """
    if not url:
        return False
    if not is_trusted_update_url(url):
        logger.warning("拒绝打开不受信任的链接: %s", url)
        return False
    try:
        return bool(webbrowser.open(url))
    except (OSError, webbrowser.Error):
        return False


def manual_checksum_hint(result: object) -> str:
    """非 Windows 手动下载更新包时给用户的 SHA256 核对提示（纯本地，不发网络）。

    POSIX 平台没有应用内更新器（不生成 ``.ps1``、不启动 PowerShell），只能手动
    下载 Release 包。这里把 API 已返回的资产 ``digest``（若有）或 ``SHA256SUMS``
    附件位置展示给用户，让手动路径也有可核对的锚点。
    """
    latest = getattr(result, 'latest', None)
    assets = tuple(getattr(latest, 'assets', ()) or ())
    lines = []
    for asset in assets:
        digest = normalize_sha256(getattr(asset, 'digest', ''))
        if digest:
            lines.append(f'{asset.name}  SHA256 {digest}')
    if lines:
        return '手动下载后请核对 SHA256：\n' + '\n'.join(lines)
    sums_asset = find_sums_asset(assets)
    if sums_asset is not None:
        return (f'请从 Release 页面下载 {sums_asset.name} 核对 SHA256'
                f'（{sums_asset.url}），确认一致后再安装。')
    return '该版本未提供 SHA256 校验文件；请只从官方 Release 页面下载。'


def format_bytes(value: object) -> str:
    """把字节数格式化成 ``12.3 MB``；无效值返回 ``—``。"""
    try:
        size = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return '—'
    if size <= 0:
        return '—'
    for unit in ('B', 'KB', 'MB', 'GB'):
        if size < 1024 or unit == 'GB':
            return f'{size:.0f} {unit}' if unit == 'B' else f'{size:.1f} {unit}'
        size /= 1024
    return f'{size:.1f} GB'


def format_check_time(timestamp: object) -> str:
    """把 ``last_check`` 时间戳格式化为 ``2026-12-06 18:00``；0 返回空串。"""
    try:
        value = float(timestamp)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return ''
    if value <= 0:
        return ''
    try:
        return time.strftime('%Y-%m-%d %H:%M', time.localtime(value))
    except (OSError, OverflowError, ValueError):
        return ''
