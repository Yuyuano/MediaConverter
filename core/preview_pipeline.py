"""libmpv 播放后端封装（视频剪辑页的预览管线）。

职责
----
* 懒加载 ``python-mpv`` / libmpv：**没有运行库时不能影响任何其它功能**，
  也不能在 import 期失败（``gui/`` 顶部 import 本模块是安全的）；
* 把 :class:`core.edit.EditModel` 的滤镜参数应用到 mpv ``vf`` 属性
  （与导出共用 :func:`core.command_builder.build_filter_chain`）；
* 应用预览画质档位（原画 / 标准 / 流畅 / 智能代理）对应的 mpv 渲染属性，
  流畅 / 智能档位还在 ``vf`` 末尾追加 720p 降采样（见
  :mod:`core.preview_quality`）；默认档位 ``original`` 不改变旧行为；
* 提供播放/暂停、绝对定位、逐帧步进、入出点 ``ab-loop`` 循环；
* 全部方法对 mpv 缺失 / 已关闭 / 属性暂不可用返回安全默认值，不向 UI 抛异常。

线程模型
--------
``python-mpv`` 的属性读写是线程安全的；事件线程只用于内部回调。本项目
**不使用 observe_property 更新界面**，GUI 用 QTimer 轮询 :attr:`time_pos`，
避免在 mpv 事件线程里操作 QWidget。

运行库查找顺序（python-mpv 1.0.8）
----------------------------------
Windows：``ctypes.util.find_library``（即 PATH / 系统库）→ **``mpv.py`` 同目录**
下的 ``mpv-2.dll`` / ``libmpv-2.dll`` / ``mpv-1.dll``。PyInstaller 打包后
``mpv.py`` 的目录是 ``_MEIPASS``，因此 Full 变体把 ``libmpv-2.dll`` 放到
``--add-binary=...;.``（包根）即可被找到。
"""
import ctypes
import ctypes.util
import logging
import os
import threading
from pathlib import Path
from typing import Optional

from . import platform_compat as pc
from .edit import EditModel
from .paths import program_dir
from .preview_quality import (
    QUALITY_ORIGINAL, QUALITY_SMOOTH, QUALITY_SMART,
    mpv_render_options, normalize_quality, preview_downscale_filter,
)

logger = logging.getLogger('MediaConverter')

#: 保护 ``ctypes.util.find_library`` 的临时替换。它是**进程级全局状态**：
#: 多个线程同时走「临时 patch → import mpv → 还原」会互相看到被替换版本，
#: 甚至提前还原导致另一个线程加载失败，因此必须串行（模块级锁）。
_MPV_IMPORT_LOCK = threading.Lock()

#: 运行库缺失时给用户的中文说明（GUI 直接展示）
MISSING_LIBRARY_HINT = (
    '未检测到可用的 libmpv 运行库（Windows 需要 libmpv-2.dll）。\n'
    '视频预览不可用；剪辑参数与导出仍然可以使用。\n'
    'Full 版已内置该运行库，Slim 版请把 libmpv-2.dll 放到程序目录或系统 PATH。')

#: mpv 相关异常。``python-mpv`` 1.0.8 没有统一的 ``MPVError``：属性不可用是
#: ``PropertyUnavailableError(AttributeError)``；关闭后是 ``ShutdownError(SystemError)``；
#: 命令错误按 ``ErrorCode.EXCEPTION_DICT`` 落到 ValueError / TypeError / RuntimeError
#: / MemoryError / NotImplementedError 等内建异常（已用 libmpv 0.42 实测）。
_MPV_ERRORS = (OSError, RuntimeError, ValueError, TypeError,
               AttributeError, SystemError, MemoryError, NotImplementedError)


class PreviewUnavailable(RuntimeError):
    """预览后端不可用（缺 python-mpv / libmpv，或创建播放器失败）"""


def _libmpv_names() -> tuple:
    """当前平台可能的 libmpv 文件名（平台判断委托 :mod:`core.platform_compat`）

    本模块不做平台分支：文件名列表由
    :func:`core.platform_compat.libmpv_names` 唯一提供（python-mpv 会按这些
    名字查找运行库）。
    """
    return pc.libmpv_names()


def local_libmpv_path() -> Optional[str]:
    """查找程序目录下的 ``libmpv/`` 运行库（源码运行 / 便携版）

    查找顺序：环境变量 ``MEDIACONVERTER_MPV_LIB``（文件或目录）→
    ``program_dir()/libmpv/``。找到返回绝对路径，否则 None。该函数只读文件
    系统，不改环境变量。

    **不搜索当前工作目录（CWD）**：从「下载目录 / 拖拽文件到 exe」启动或
    在任意目录执行脚本时，CWD 里恰好存在的 ``libmpv*.so*`` / ``libmpv-2.dll``
    会被直接加载执行，属于不可信路径加载。程序目录与显式环境变量是受控来源。
    """
    candidates = []
    override = os.environ.get('MEDIACONVERTER_MPV_LIB', '').strip()
    if override:
        path = Path(override)
        if path.is_file():
            return str(path.resolve())
        candidates.append(path)
    candidates.append(program_dir() / 'libmpv')
    names = _libmpv_names()
    for directory in candidates:
        try:
            if not directory.is_dir():
                continue
        except OSError:
            continue
        for name in names:
            candidate = directory / name
            if candidate.is_file():
                return str(candidate.resolve())
        try:
            for candidate in sorted(directory.glob('libmpv*.so*')):
                if candidate.is_file():
                    return str(candidate.resolve())
        except OSError:
            continue
    return None


def _import_mpv_with_dir(library_path: str):
    """临时让 ``ctypes.util.find_library('mpv')`` 指向项目内运行库后 import

    python-mpv 在 import 期用 ``ctypes.util.find_library`` 找 DLL；把程序目录的
    ``libmpv/`` 交给它，避免修改用户 PATH（进程内、import 完成后立即还原）。

    整个 patch → import → 还原过程由模块级 ``_MPV_IMPORT_LOCK`` 串行保护，
    且 ``finally`` 保证 import 抛异常时也一定还原 ``find_library``。
    """
    with _MPV_IMPORT_LOCK:
        original = ctypes.util.find_library

        def _patched(name: str):
            if 'mpv' in (name or '').lower():
                return library_path
            return original(name)

        ctypes.util.find_library = _patched
        try:
            import mpv
            return mpv
        finally:
            ctypes.util.find_library = original


def mpv_available() -> bool:
    """当前环境是否可用 libmpv（只做 import 探测，不创建播放器）

    注意 ``python-mpv`` 在 **模块 import 期**加载 libmpv：缺 DLL 抛 ``OSError``，
    libmpv API 过旧抛 ``RuntimeError``，包本身没装则是 ``ImportError``。
    除了系统 PATH / site-packages，也会尝试程序目录 ``libmpv/`` 下的运行库。
    """
    try:
        _load_mpv()
        return True
    except PreviewUnavailable:
        return False


def _load_mpv():
    """导入 ``python-mpv``；失败统一转 :class:`PreviewUnavailable`

    先常规 import（PATH / site-packages），失败后若程序目录有 ``libmpv/``
    运行库，则临时改写 ``ctypes.util.find_library`` 后重试（不改环境变量）。
    """
    try:
        import mpv
        return mpv
    except (ImportError, OSError, RuntimeError) as first_error:
        library = local_libmpv_path()
        if library:
            try:
                return _import_mpv_with_dir(library)
            except (ImportError, OSError, RuntimeError) as second_error:
                logger.warning("从 %s 加载 libmpv 失败: %s", library, second_error)
                raise PreviewUnavailable(MISSING_LIBRARY_HINT) from second_error
        raise PreviewUnavailable(MISSING_LIBRARY_HINT) from first_error


class PreviewPipeline:
    """把 EditModel 应用到 libmpv 的薄封装（player 可注入，便于单测）"""

    def __init__(self, player=None):
        #: 保护 ``_player`` / 状态字段：mpv 的 ``terminate`` 不可与属性调用并发，
        #: 而 UI 线程的 ``apply_*`` / 轮询 ``time_pos`` 与切换素材、关闭可能来自
        #: 不同线程；用可重入锁把「读 _player → 调用 → 写状态」串行化。
        self._lock = threading.RLock()
        self._player = player
        self._closed = False
        self._vf = ''
        #: vf 缓存键里的画质档位（同一个 vf 串只对应一个档位）
        self._vf_quality: Optional[str] = None
        #: 已成功应用的渲染画质档位（None = 尚未应用）
        self._quality: Optional[str] = None

    # ── 创建 / 可用性 ───────────────────────────────────
    @classmethod
    def available(cls) -> bool:
        return mpv_available()

    @classmethod
    def create(cls, window_id: int) -> "PreviewPipeline":
        """在指定原生窗口 id 上创建嵌入播放器

        Args:
            window_id: ``QWidget.winId()`` 的整数形式

        Returns:
            PreviewPipeline: 已创建的管线

        Raises:
            PreviewUnavailable: 缺 python-mpv / libmpv，或 mpv 初始化失败
        """
        mpv = _load_mpv()
        try:
            player = mpv.MPV(
                wid=str(int(window_id)),
                vo='gpu',
                hwdec='auto-safe',
                osc=False,
                input_default_bindings=False,
                input_vo_keyboard=False,
                # 嵌入式 GUI 不需要 mpv 往终端打 warn/info 日志（FFmpeg mov
                # demuxer 的 "timescale not set" 等无害告警会污染控制台）；
                # 保留 error 级便于诊断，业务告警由本项目 logger 负责。
                msg_level='all=error',
            )
        except _MPV_ERRORS as exc:
            logger.warning("创建 mpv 播放器失败: %s", exc)
            raise PreviewUnavailable(MISSING_LIBRARY_HINT) from exc
        pipeline = cls(player)
        pipeline.set_paused(True)
        return pipeline

    @property
    def closed(self) -> bool:
        with self._lock:
            return self._closed

    @property
    def player(self):
        """底层 mpv 对象（测试 / 诊断用；业务代码不要直接操作）"""
        with self._lock:
            return self._player

    # ── 播放控制 ────────────────────────────────────────
    def open(self, path: str, start: Optional[float] = None) -> bool:
        """加载文件并保持暂停（由用户点播放）

        Args:
            path: 视频路径
            start: 载入后立即定位到的源内秒数（``None`` = 从头）。mpv 的
                ``loadfile`` 支持 per-file ``start`` 选项：异步加载还没完成时
                发出的 ``seek`` 可能被丢弃（跨段点击时间轴实测会回到 0），
                用它可以把定位和加载合成一次操作。
        """
        def _open():
            if start is None:
                self._player.play(path)
            else:
                self._player.loadfile(path, start=float(max(0.0, start)))
            return True
        return bool(self._call(_open, default=False))

    def close(self):
        """终止 mpv（窗口销毁 / 页面清理时调用，幂等）"""
        with self._lock:
            if self._closed:
                return
            self._closed = True
            player, self._player = self._player, None
            if player is None:
                return
            try:
                player.terminate()
            except _MPV_ERRORS as exc:
                logger.debug("关闭 mpv 时出错（忽略）: %s", exc)

    def set_paused(self, paused: bool) -> bool:
        def _set():
            self._player.pause = bool(paused)
            return True
        return bool(self._call(_set, default=False))

    def toggle_pause(self) -> bool:
        with self._lock:
            return self.set_paused(not self.paused)

    @property
    def paused(self) -> bool:
        value = self._call(lambda: self._player.pause, default=True)
        return bool(value) if isinstance(value, bool) else True

    def seek(self, seconds: float, exact: bool = True) -> bool:
        """绝对定位到指定秒（``exact`` 时逐帧精确，用于入点预览）

        mpv 0.30+ 的 seek 命令使用组合 flag 字符串；``absolute+exact`` 已用
        libmpv 0.42 实测（``seek 1.5 absolute+exact`` 落到 1.5）。
        """
        def _seek():
            flags = 'absolute+exact' if exact else 'absolute+keyframes'
            self._player.command('seek', float(max(0.0, seconds)), flags)
            return True
        return bool(self._call(_seek, default=False))

    def frame_step(self, direction: int = 1) -> bool:
        """逐帧步进（暂停状态下才有效）；direction < 0 后退一帧"""
        command = 'frame-step' if direction >= 0 else 'frame-back-step'
        return bool(self._call(lambda: self._player.command(command),
                               default=False))

    # ── 预览参数 ────────────────────────────────────────
    def apply_quality(self, quality: str) -> bool:
        """把预览画质档位对应的渲染属性应用到播放器（幂等，失败不抛异常）。

        Args:
            quality: 画质档位（``original`` / ``standard`` / ``smooth`` /
                ``smart``）；非法值经
                :func:`core.preview_quality.normalize_quality` 回退默认档位

        Returns:
            bool: 是否应用成功。重复设置相同档位直接返回 ``True``；player
            尚未创建 / 已关闭或 mpv 拒绝写入某属性时返回 ``False``（只写
            debug 日志，不影响预览继续以旧设置播放）
        """
        normalized = normalize_quality(quality)
        with self._lock:
            if self._player is None or self._closed:
                return False
            if normalized == self._quality:
                return True
            options = mpv_render_options(normalized)

            def _apply():
                # python-mpv 的 __setattr__ 会把下划线转成 mpv 的连字符属性名
                for name, value in options.items():
                    setattr(self._player, name.replace('-', '_'), value)
                return True

            try:
                applied = bool(self._call(_apply, default=False))
            except _MPV_ERRORS as exc:
                # _call 已兜底；这里再防御自定义 player（单测替身）抛出的异常
                logger.debug("应用预览画质失败（%s）: %s", normalized, exc)
                return False
            if not applied:
                logger.debug("应用预览画质失败（%s）：mpv 属性不可写，保持原设置",
                             normalized)
                return False
            self._quality = normalized
            return True

    def apply_model(self, model: EditModel, preview_width: int = 1280,
                    preview_height: int = 720, *,
                    quality: str = QUALITY_ORIGINAL) -> bool:
        """把模型里的滤镜参数应用到 mpv ``vf``（重复调用相同值会跳过）。

        流畅 / 智能代理档位会在滤镜链**末尾**追加
        :func:`core.preview_quality.preview_downscale_filter`（720p 降采样，
        只缩不放），顺序为 crop → transpose → flip → scale → fps → denoise
        → 降采样。默认 ``original`` 与旧行为完全一致（不追加降采样）。

        Args:
            model: 剪辑模型
            preview_width / preview_height: 预览画布上限（传给
                ``EditModel.to_mpv_vf``，用于限制用户设置的输出尺寸）
            quality: 画质档位；``smooth`` / ``smart`` 追加降采样。页面在智能
                代理未就绪时应传 ``smooth`` 兜底（``smart`` 同样按流畅处理）

        Returns:
            bool: 是否应用成功；``vf`` 未变化时直接返回 ``True``
        """
        normalized = normalize_quality(quality)
        vf = model.to_mpv_vf(preview_width, preview_height)
        if normalized in (QUALITY_SMOOTH, QUALITY_SMART):
            downscale = preview_downscale_filter()
            if downscale not in vf:
                vf = f'{vf},{downscale}' if vf else downscale
        with self._lock:
            if vf == self._vf and normalized == self._vf_quality:
                return True

            def _apply():
                self._player.vf = vf or ''
                return True

            if not bool(self._call(_apply, default=False)):
                return False
            self._vf = vf
            self._vf_quality = normalized
            return True

    def set_ab_loop(self, start: Optional[float],
                    end: Optional[float]) -> bool:
        """设置入/出点循环播放；``end`` 为 ``None`` 时不循环"""
        def _set():
            self._player.ab_loop_a = float(max(0.0, start or 0.0))
            self._player.ab_loop_b = 'no' if end is None else float(max(0.0, end))
            return True
        return bool(self._call(_set, default=False))

    def clear_ab_loop(self) -> bool:
        return self.set_ab_loop(0.0, None)

    # ── 状态读取 ────────────────────────────────────────
    @property
    def time_pos(self) -> float:
        value = self._call(lambda: self._player.time_pos, default=None)
        try:
            return max(0.0, float(value))
        except (TypeError, ValueError):
            return 0.0

    @property
    def duration(self) -> float:
        value = self._call(lambda: self._player.duration, default=None)
        try:
            return max(0.0, float(value))
        except (TypeError, ValueError):
            return 0.0

    @property
    def idle_active(self) -> bool:
        """播放结束 / 尚未加载时 mpv 的 idle 状态"""
        value = self._call(lambda: self._player.idle_active, default=False)
        return bool(value) if isinstance(value, bool) else False

    def _call(self, func, default=None):
        """执行 mpv 调用；未创建 / 已关闭 / 属性不可用一律返回 ``default``"""
        with self._lock:
            if self._player is None or self._closed:
                return default
            try:
                return func()
            except _MPV_ERRORS as exc:
                logger.debug("mpv 调用失败（降级）: %s", exc)
                return default
