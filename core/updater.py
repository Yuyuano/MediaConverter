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
    ``*-setup.exe``，退出后由更新脚本静默运行安装程序；
  - **便携版**（解压 zip 运行）：下载 ``*.zip``，由生成的 PowerShell 更新器
    等待主进程退出后解压覆盖（保留 ``history/`` 与 ``tmp/``），再重启程序；
  - **源码运行**（未冻结）：不替换文件，只提供 Release 页面。
* 自动检查默认开启、24 小时节流；用户偏好持久化在 ``history/update.json``，
  GUI 与 TUI 共用同一份设置。
* **平台降级**：更新器脚本是 PowerShell，应用内自动更新仅在 Windows 可用。
  Linux / macOS 上 ``should_auto_check()`` 恒为 False（不发网络请求）、更新包
  选择返回 None、``build_update_script()`` / ``apply_update()`` 抛
  :class:`UpdateError` 且**不会**生成 ``.ps1`` 或启动 ``powershell.exe``；
  UI 只提示用户手动下载 Release 包。手动「检查更新」在所有平台仍然可用。
"""

import json
import logging
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import webbrowser
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, Optional, Tuple

from core import paths, platform_compat as pc
from core.constants import (
    APP_RELEASES_URL, APP_REPO_NAME, APP_REPO_OWNER, APP_VERSION,
)

logger = logging.getLogger('MediaConverter')

REPO = f'{APP_REPO_OWNER}/{APP_REPO_NAME}'
LATEST_RELEASE_API = f'https://api.github.com/repos/{REPO}/releases/latest'
CHECK_INTERVAL_SECONDS = 24 * 60 * 60
DOWNLOAD_CHUNK_SIZE = 64 * 1024
USER_AGENT = f'MediaConverter/{APP_VERSION}'

_VERSION_RE = re.compile(r'[vV]?(\d+(?:\.\d+)*)')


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
    """当前平台是否支持应用内自动更新（下载 + 静默安装 + 重启）。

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
    """GitHub Release 中的一个附件。"""
    name: str
    url: str
    size: int = 0
    content_type: str = ''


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
    """一次更新检查的结果（失败也通过该结构返回，不抛异常给 UI）。"""
    ok: bool
    current_version: str = APP_VERSION
    latest: Optional[ReleaseInfo] = None
    error: str = ''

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


def should_auto_check(settings: 'UpdateSettings', now: Optional[float] = None) -> bool:
    """是否允许自动检查更新：平台支持 + 设置开关 + 24h 节流 + 测试环境变量闸门。

    非 Windows 平台恒为 False（不发任何网络请求）；手动检查不受影响。
    环境变量 ``MEDIACONVERTER_NO_UPDATE_CHECK=1`` 会关闭自动检查（测试 / CI 用）。
    """
    if os.environ.get('MEDIACONVERTER_NO_UPDATE_CHECK', '').strip().lower() in (
            '1', 'true', 'yes', 'on'):
        return False
    return settings.should_auto_check(now)


def _as_bool(value: object, default: bool) -> bool:
    return value if isinstance(value, bool) else default


def _as_float(value: object) -> float:
    try:
        return float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 0.0


def _as_str(value: object) -> str:
    return value if isinstance(value, str) else ''


@dataclass
class UpdateSettings:
    """更新相关用户偏好。

    ``auto_check`` 默认开启；``auto_download`` 默认开启（发现新版本即后台下载）；
    ``browser_on_update`` 开启时「立即更新」改为用浏览器打开下载页；
    ``ignored_version`` 记录「不再提醒」选择的版本号。
    """
    auto_check: bool = True
    auto_download: bool = True
    browser_on_update: bool = False
    ignored_version: str = ''
    last_check: float = 0.0
    downloaded_version: str = ''
    downloaded_path: str = ''
    _path: Optional[Path] = field(default=None, repr=False, compare=False)

    # ── 序列化 ──
    @classmethod
    def load(cls, path: Optional[Path] = None) -> 'UpdateSettings':
        """从磁盘读取设置；文件缺失 / 损坏 / 类型异常时回退默认值。"""
        target = Path(path) if path is not None else settings_path()
        data: Dict[str, object] = {}
        try:
            if target.is_file():
                raw = json.loads(target.read_text(encoding='utf-8'))
                if isinstance(raw, dict):
                    data = raw
        except (OSError, UnicodeDecodeError, json.JSONDecodeError, TypeError) as exc:
            logger.debug(f"更新设置读取失败，使用默认值: {exc}")
        return cls(
            auto_check=_as_bool(data.get('auto_check'), True),
            auto_download=_as_bool(data.get('auto_download'), True),
            browser_on_update=_as_bool(data.get('browser_on_update'), False),
            ignored_version=_as_str(data.get('ignored_version')),
            last_check=_as_float(data.get('last_check')),
            downloaded_version=_as_str(data.get('downloaded_version')),
            downloaded_path=_as_str(data.get('downloaded_path')),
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
        }

    def save(self) -> None:
        """原子写入设置文件；不可写时只告警，不影响程序运行。"""
        target = self._path if self._path is not None else settings_path()
        temp_name = ''
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            fd, temp_name = tempfile.mkstemp(
                prefix='update.', suffix='.tmp', dir=str(target.parent))
            with os.fdopen(fd, 'w', encoding='utf-8') as handle:
                json.dump(self.to_dict(), handle, ensure_ascii=False, indent=2)
            os.replace(temp_name, target)
            self._path = target
        except OSError as exc:
            logger.warning(f"更新设置保存失败: {exc}")
            if temp_name:
                try:
                    os.unlink(temp_name)
                except OSError:
                    pass

    # ── 行为 ──
    def should_auto_check(self, now: Optional[float] = None) -> bool:
        """是否满足「平台支持 + 开启自动检查 + 距上次检查满 24 小时」。

        非 Windows 平台（Linux / macOS）直接返回 False：既不读取
        ``last_check``，也不会触发任何网络请求；用户仍可手动点「检查更新」。
        """
        if not auto_update_supported():
            return False
        if not self.auto_check:
            return False
        current = time.time() if now is None else float(now)
        return (current - _as_float(self.last_check)) >= CHECK_INTERVAL_SECONDS

    def mark_checked(self, when: Optional[float] = None) -> None:
        self.last_check = time.time() if when is None else float(when)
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

    def remember_download(self, version: object, path: object) -> None:
        """记录已下载的更新包，避免重复下载。"""
        self.downloaded_version = normalize_version(version) or _as_str(version)
        self.downloaded_path = str(path)
        self.save()

    def existing_download(self, version: object) -> Optional[Path]:
        """返回该版本已下载且仍存在的更新包路径。"""
        if not self.downloaded_version:
            return None
        if normalize_version(self.downloaded_version) != normalize_version(version):
            return None
        if not self.downloaded_path:
            return None
        candidate = Path(self.downloaded_path)
        try:
            return candidate if candidate.is_file() else None
        except OSError:
            return None


# ══════════════════════════════════════════════════════════
#  GitHub 网络访问
# ══════════════════════════════════════════════════════════
def _http_get_json(url: str, timeout: float) -> object:
    """请求 GitHub API 并解析 JSON（测试可整体 mock 本函数）。"""
    request = urllib.request.Request(url, headers={
        'User-Agent': USER_AGENT,
        'Accept': 'application/vnd.github+json',
        'X-GitHub-Api-Version': '2022-11-28',
    })
    with urllib.request.urlopen(request, timeout=timeout) as response:
        raw = response.read()
    return json.loads(raw.decode('utf-8', errors='replace'))


def _open_stream(url: str, timeout: float):
    """打开下载流（测试可整体 mock 本函数）。"""
    request = urllib.request.Request(url, headers={
        'User-Agent': USER_AGENT,
        'Accept': 'application/octet-stream',
    })
    return urllib.request.urlopen(request, timeout=timeout)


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
            assets.append(ReleaseAsset(
                name=name,
                url=url,
                size=int(_as_float(item.get('size'))),
                content_type=str(item.get('content_type') or ''),
            ))
    return ReleaseInfo(
        version=version,
        tag=tag or f'v{version}',
        title=str(payload.get('name') or payload.get('tag_name') or f'v{version}'),
        notes=str(payload.get('body') or ''),
        page_url=str(payload.get('html_url') or APP_RELEASES_URL),
        published_at=str(payload.get('published_at') or ''),
        assets=tuple(assets),
    )


def check_for_update(
    current_version: Optional[str] = None,
    timeout: float = 15.0,
    api_url: Optional[str] = None,
) -> UpdateCheckResult:
    """检查 GitHub 上的最新 Release。

    网络 / API / 解析错误都转换成 ``ok=False`` 的结果，不向 UI 抛异常。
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
            message = 'GitHub API 请求受限或过于频繁，请稍后再试'
        else:
            message = f'GitHub 返回错误（HTTP {exc.code}）'
        return UpdateCheckResult(False, current, error=message)
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        reason = getattr(exc, 'reason', exc)
        return UpdateCheckResult(False, current, error=f'无法连接 GitHub：{reason}')
    except (ValueError, TypeError, KeyError, json.JSONDecodeError) as exc:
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
    # 容错：发布包版本号写法不完全一致时，按前缀 / 变体 / 扩展名匹配
    prefix = 'mediaconvertertui-v' if build_info.ui == 'tui' else 'mediaconverter-v'
    extension = '.exe' if build_info.installed else '.zip'
    variant = build_info.variant if build_info.variant in ('full', 'slim') else 'full'
    for asset in assets:
        name = asset.name.lower()
        if not name.startswith(prefix) or not name.endswith(extension):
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
    """程序内的更新缓存目录（``tmp/updates``）。"""
    directory = paths.tmp_dir() / 'updates'
    try:
        directory.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    return directory


def _safe_unlink(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass


def download_update(
    asset: ReleaseAsset,
    dest_dir: Optional[Path] = None,
    timeout: float = 90.0,
    progress: Optional[Callable[[int, int], None]] = None,
    cancel: Optional[threading.Event] = None,
) -> Path:
    """下载更新包到 ``tmp/updates``，返回本地路径。

    Args:
        asset: Release 附件
        dest_dir: 覆盖下载目录（测试用）
        timeout: 单次连接 / 读取超时（秒）
        progress: 进度回调 ``(已下载字节, 总字节)``；总字节未知时为 0
        cancel: 取消事件；置位后抛 :class:`UpdateCancelled`

    Raises:
        UpdateCancelled: 用户取消
        UpdateError: 网络 / 磁盘 / 下载不完整
    """
    target_dir = Path(dest_dir) if dest_dir is not None else updates_dir()
    try:
        target_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise UpdateError(f'无法创建更新缓存目录：{exc}') from exc

    filename = Path(asset.name).name
    if not filename or filename in ('.', '..'):
        raise UpdateError('更新包文件名无效')
    target = target_dir / filename
    part = target.with_name(target.name + '.part')
    if cancel is not None and cancel.is_set():
        raise UpdateCancelled()

    try:
        with _open_stream(asset.url, timeout) as response:
            total = int(response.headers.get('Content-Length') or 0) or int(asset.size or 0)
            downloaded = 0
            with open(part, 'wb') as handle:
                while True:
                    if cancel is not None and cancel.is_set():
                        raise UpdateCancelled()
                    chunk = response.read(DOWNLOAD_CHUNK_SIZE)
                    if not chunk:
                        break
                    handle.write(chunk)
                    downloaded += len(chunk)
                    if progress is not None:
                        try:
                            progress(downloaded, total)
                        except (RuntimeError, TypeError):
                            pass
        if downloaded <= 0:
            raise UpdateError('下载到的更新包为空')
        if total > 0 and downloaded != total:
            raise UpdateError(f'下载不完整（{downloaded}/{total} 字节）')
        os.replace(part, target)
        return target
    except UpdateCancelled:
        _safe_unlink(part)
        raise
    except UpdateError:
        _safe_unlink(part)
        raise
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        _safe_unlink(part)
        raise UpdateError(f'下载失败：{exc}') from exc


# ══════════════════════════════════════════════════════════
#  更新器（等待退出 → 安装 / 解压覆盖 → 重启）
# ══════════════════════════════════════════════════════════
def _ps_quote(value: object) -> str:
    """PowerShell 单引号字符串（内部单引号双写转义）。"""
    return "'" + str(value).replace("'", "''") + "'"


def build_update_script(
    package_path: Path,
    build_info: BuildInfo,
    wait_pid: int,
    stage_dir: Optional[Path] = None,
) -> str:
    """生成 PowerShell 更新脚本（纯字符串，便于单测）。

    * 安装版：等待主进程退出后静默运行 setup.exe；
    * 便携版：等待主进程退出 → 解压 zip 到程序内暂存目录 → robocopy 覆盖
      （排除 history / tmp）→ 启动新程序 → 清理。

    Raises:
        UpdateError: 当前平台不支持应用内自动更新（非 Windows）
        ValueError: 源码运行（未冻结）没有可替换的程序目录
    """
    if not auto_update_supported():
        raise UpdateError(AUTO_UPDATE_UNSUPPORTED_MESSAGE)
    if build_info.is_source:
        raise ValueError('源码运行不支持自动更新')
    package = Path(package_path)
    app_dir = Path(build_info.program_dir)
    executable = Path(build_info.exe_path) if build_info.exe_path else (
        app_dir / ('MediaConverterTUI.exe' if build_info.ui == 'tui' else 'MediaConverter.exe')
    )
    log_path = updates_dir() / 'apply_update.log'
    stage = Path(stage_dir) if stage_dir is not None else updates_dir() / 'stage'
    header = f"""# MediaConverter v{APP_VERSION} 自动更新脚本（由程序生成，请勿手动修改）
$ErrorActionPreference = 'Stop'
$AppDir = {_ps_quote(app_dir)}
$Package = {_ps_quote(package)}
$WaitPid = {int(wait_pid)}
$LogPath = {_ps_quote(log_path)}

function Write-UpdateLog([string]$Message) {{
    try {{
        Add-Content -LiteralPath $LogPath -Encoding UTF8 `
            -Value ('[{{0}}] {{1}}' -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $Message)
    }} catch {{ }}
}}

Write-UpdateLog '更新器已启动，等待主程序退出'
try {{
    while (Get-Process -Id $WaitPid -ErrorAction SilentlyContinue) {{
        Start-Sleep -Milliseconds 400
    }}
    Write-UpdateLog '主程序已退出'
"""
    if build_info.installed:
        body = f"""    $proc = Start-Process -FilePath $Package `
        -ArgumentList '/SILENT', '/CLOSEAPPLICATIONS', '/NORESTART' -PassThru -Wait
    Write-UpdateLog ('安装程序退出码: ' + $proc.ExitCode)
    if ($proc.ExitCode -ne 0) {{
        throw ('安装程序返回码 ' + $proc.ExitCode)
    }}
    Remove-Item -LiteralPath $Package -Force -ErrorAction SilentlyContinue
    if (Test-Path -LiteralPath {_ps_quote(executable)}) {{
        Start-Process -FilePath {_ps_quote(executable)} -WorkingDirectory $AppDir
    }}
"""
    else:
        body = f"""    $Stage = {_ps_quote(stage)}
    if (Test-Path -LiteralPath $Stage) {{
        Remove-Item -LiteralPath $Stage -Recurse -Force
    }}
    New-Item -ItemType Directory -Path $Stage -Force | Out-Null
    Expand-Archive -LiteralPath $Package -DestinationPath $Stage -Force
    $Src = Get-ChildItem -LiteralPath $Stage -Directory | Select-Object -First 1
    if ($null -eq $Src) {{
        throw '更新包内缺少程序目录'
    }}
    & robocopy $Src.FullName $AppDir /E `
        /XD (Join-Path $AppDir 'history') (Join-Path $AppDir 'tmp') `
        /NFL /NDL /NJH /NJS /NP | Out-Null
    if ($LASTEXITCODE -ge 8) {{
        throw ('解压覆盖失败，robocopy 退出码 ' + $LASTEXITCODE)
    }}
    Write-UpdateLog '文件已覆盖'
    Start-Process -FilePath {_ps_quote(executable)} -WorkingDirectory $AppDir
    Remove-Item -LiteralPath $Stage -Recurse -Force -ErrorAction SilentlyContinue
    Remove-Item -LiteralPath $Package -Force -ErrorAction SilentlyContinue
"""
    footer = """    Write-UpdateLog '更新完成'
} catch {
    Write-UpdateLog ('更新失败: ' + $_.Exception.Message)
}
"""
    return header + body + footer


def apply_update(
    package_path: Path,
    build_info: BuildInfo,
    wait_pid: int,
    stage_dir: Optional[Path] = None,
) -> Path:
    """写出更新脚本并启动独立更新进程，返回脚本路径。

    调用方（GUI / TUI）应在调用后立即退出程序：脚本会等待 ``wait_pid``
    对应的进程结束，再安装 / 解压覆盖并重启新版本。

    Note:
        仅 Windows 可用。非 Windows 平台在写任何文件之前就抛
        :class:`UpdateError`，不会生成 ``.ps1``，也不会启动
        ``powershell.exe``。

    Raises:
        UpdateError: 平台不支持、更新包缺失 / 不匹配或无法启动更新进程
    """
    if not auto_update_supported():
        raise UpdateError(AUTO_UPDATE_UNSUPPORTED_MESSAGE)
    if build_info.is_source:
        raise UpdateError('源码运行不支持自动更新，请使用 Git 拉取更新')
    package = Path(package_path)
    try:
        exists = package.is_file()
    except OSError:
        exists = False
    if not exists:
        raise UpdateError('更新包不存在，请重新下载')
    extension = package.suffix.lower()
    if build_info.installed and extension != '.exe':
        raise UpdateError('安装版需要使用 setup.exe 更新包')
    if not build_info.installed and extension != '.zip':
        raise UpdateError('便携版需要使用 zip 更新包')

    script_text = build_update_script(package, build_info, wait_pid, stage_dir)
    script_path = updates_dir() / 'apply_update.ps1'
    try:
        script_path.parent.mkdir(parents=True, exist_ok=True)
        script_path.write_text(script_text, encoding='utf-8-sig')
    except OSError as exc:
        raise UpdateError(f'无法写入更新脚本：{exc}') from exc

    flags = 0
    for name in ('CREATE_NO_WINDOW', 'DETACHED_PROCESS', 'CREATE_NEW_PROCESS_GROUP'):
        flags |= getattr(subprocess, name, 0)
    try:
        subprocess.Popen(
            ['powershell.exe', '-NoProfile', '-ExecutionPolicy', 'Bypass',
             '-File', str(script_path)],
            cwd=str(updates_dir()),
            creationflags=flags,
            close_fds=True,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except OSError as exc:
        raise UpdateError(f'无法启动更新程序：{exc}') from exc
    return script_path


# ══════════════════════════════════════════════════════════
#  小工具
# ══════════════════════════════════════════════════════════
def open_url(url: str) -> bool:
    """用系统默认浏览器打开链接；失败返回 False（不抛异常）。"""
    if not url:
        return False
    try:
        return bool(webbrowser.open(url))
    except (OSError, webbrowser.Error):
        return False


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
