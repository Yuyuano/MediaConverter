"""预览画质档位的纯逻辑（不依赖 Qt / libmpv / 子进程）。

职责
----
* 定义四档预览画质常量与中文标签（设置页 / 剪辑页共用）；
* 判断「智能代理」档位是否需要为源视频生成低分辨率代理；
* 生成 mpv 用的降采样滤镜片段（流畅 / 智能档位追加到 ``vf`` 末尾）；
* 生成各档位要写入 mpv 的渲染属性表（由
  :meth:`core.preview_pipeline.PreviewPipeline.apply_quality` 应用）。

本模块只做常量、归一化与字符串 / 字典生成，**不 import Qt、不 import mpv**：
缺 libmpv 运行库时也能安全导入，``gui/`` 顶层 import 不会触发运行库加载。

mpv 兼容性（已用真实 libmpv 0.42 / python-mpv 1.0.8 实测）
---------------------------------------------------------
* 属性名与取值：``scale`` / ``dscale`` / ``vd-lavc-fast`` /
  ``vd-lavc-skiploopfilter`` / ``framedrop`` / ``interpolation`` / ``deband``
  都能作为运行时属性写入；``yes`` / ``no`` 字符串会被 mpv 转换成布尔值。
* ``vf`` 参数里的逗号：mpv 的滤镜列表用 ``,`` 分隔，``min(iw,1280)`` 里的
  逗号必须用**双引号**（``"..."``）或 ``[...]`` 包住。实测单引号、反斜杠
  转义（``\\,``）都会让 mpv 返回 ``MPV_ERROR_PROPERTY_FORMAT``（-9），
  只有双引号写法能成功解析（见 :func:`preview_downscale_filter`）。
"""
import math

#: 原画：不做额外降采样，用高质量缩放与解码
QUALITY_ORIGINAL = 'original'
#: 标准：兼顾画质与流畅度
QUALITY_STANDARD = 'standard'
#: 流畅：低质量缩放 + 解码器快速模式，优先保证不卡顿
QUALITY_SMOOTH = 'smooth'
#: 智能代理：大分辨率 / 高码率源优先播放低分辨率代理，未就绪时回退流畅档
QUALITY_SMART = 'smart'

#: 合法画质档位（顺序即设置页展示顺序）
QUALITY_VALUES = (QUALITY_ORIGINAL, QUALITY_STANDARD, QUALITY_SMOOTH, QUALITY_SMART)

#: 档位 → 中文标签（GUI 直接展示）
QUALITY_LABELS = {
    QUALITY_ORIGINAL: '原画',
    QUALITY_STANDARD: '标准',
    QUALITY_SMOOTH: '流畅',
    QUALITY_SMART: '智能代理',
}

#: 默认画质档位（智能代理：小视频走原画输出，大视频才生成代理）
DEFAULT_QUALITY = QUALITY_SMART

#: 智能代理触发阈值：像素数 / 单边尺寸 / 码率（bps）
_SMART_MAX_PIXELS = 1920 * 1080
_SMART_MAX_WIDTH = 1920
_SMART_MAX_HEIGHT = 1080
_SMART_MAX_BITRATE = 20_000_000

#: 预览降采样默认画布上限（720p）
_DEFAULT_MAX_WIDTH = 1280
_DEFAULT_MAX_HEIGHT = 720

#: 滤镜尺寸下限（避免 0 / 负数进入滤镜串）
_MIN_EDGE = 2

#: 各档位要写入 mpv 的渲染属性（属性名使用 mpv 原生的连字符形式）。
#: 取值均经真实 libmpv 0.42 实测可写；不确定的属性不要加进来。
_RENDER_OPTIONS = {
    QUALITY_ORIGINAL: {
        # 原画：最高质量缩放，不做解码器快速 / 跳帧
        'scale': 'lanczos',
        'dscale': 'mitchell',
        'vd-lavc-fast': 'no',
        'vd-lavc-skiploopfilter': 'none',
        'framedrop': 'no',
        'interpolation': 'no',
        'deband': 'no',
    },
    QUALITY_STANDARD: {
        # 标准：中等质量缩放，允许解码 / 显示环节掉帧保流畅
        'scale': 'bicubic',
        'dscale': 'bilinear',
        'vd-lavc-fast': 'no',
        'vd-lavc-skiploopfilter': 'none',
        'framedrop': 'decoder+vo',
        'interpolation': 'no',
        'deband': 'no',
    },
    QUALITY_SMOOTH: {
        # 流畅：双线性缩放 + 解码器快速模式，优先不卡顿
        'scale': 'bilinear',
        'dscale': 'bilinear',
        'vd-lavc-fast': 'yes',
        'vd-lavc-skiploopfilter': 'all',
        'framedrop': 'decoder+vo',
        'interpolation': 'no',
        'deband': 'no',
    },
}


def _non_negative_float(value) -> float:
    """收敛成有限非负浮点数；``None`` / 非法值 / 负数 / NaN / inf 返回 0.0"""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return 0.0
    if not math.isfinite(number) or number < 0:
        return 0.0
    return number


def _normalized_edge(value, default: int) -> int:
    """滤镜尺寸参数收敛：非法 / < 2 时回退默认值（避免生成 ``min(iw,0)``）"""
    number = _non_negative_float(value)
    if number < _MIN_EDGE:
        return default
    return int(number)


def normalize_quality(value) -> str:
    """把外部传入的画质档位归一化为合法常量。

    非法值、空字符串、``None``、非字符串（如数字）统一回退
    :data:`DEFAULT_QUALITY`（智能代理）；合法值忽略大小写与首尾空白。

    Args:
        value: 任意外部输入（设置项、配置、界面信号等）

    Returns:
        str: 一定属于 :data:`QUALITY_VALUES` 的档位常量
    """
    if not isinstance(value, str):
        return DEFAULT_QUALITY
    normalized = value.strip().lower()
    return normalized if normalized in QUALITY_VALUES else DEFAULT_QUALITY


def smart_needs_proxy(width, height, bitrate=0) -> bool:
    """判断「智能代理」档位是否需要为源视频生成低分辨率代理。

    满足任一条件即需要代理（阈值按 1080p / 20 Mbps 设定）：

    * 像素数 > ``1920 * 1080``；
    * 宽 > 1920 或 高 > 1080（单边超限，含竖屏 1080×1920）；
    * 码率 > 20_000_000 bps。

    Args:
        width: 源视频宽（像素）；``None`` / 非法值按 0 处理
        height: 源视频高（像素）；``None`` / 非法值按 0 处理
        bitrate: 源视频码率（bps）；``None`` / 非法值按 0 处理

    Returns:
        bool: 是否需要生成 / 播放代理文件
    """
    safe_width = int(_non_negative_float(width))
    safe_height = int(_non_negative_float(height))
    safe_bitrate = _non_negative_float(bitrate)
    if safe_width > _SMART_MAX_WIDTH or safe_height > _SMART_MAX_HEIGHT:
        return True
    if safe_width * safe_height > _SMART_MAX_PIXELS:
        return True
    return safe_bitrate > _SMART_MAX_BITRATE


def preview_downscale_filter(max_width=1280, max_height=720) -> str:
    """生成预览用降采样 ``vf`` 片段（只缩小、不放大、保持宽高比）。

    表达式在**运行时**取源尺寸与画布上限的较小值，再用
    ``force_original_aspect_ratio=decrease`` 等比缩进画布：

    * 3840×2160 → 1280×720；
    * 640×360 → 保持 640×360（不放大）；
    * 1080×1920（竖屏）→ 405×720。

    逗号转义说明（实测 libmpv 0.42）：mpv 的 ``vf`` 列表以 ``,`` 分隔参数，
    ``min(iw,1280)`` 里的逗号必须用**双引号**包住；单引号或 ``\\,`` 会让
    mpv 报 ``MPV_ERROR_PROPERTY_FORMAT``（-9），因此固定使用双引号写法。
    该写法与 FFmpeg 的 scale 滤镜语法一致。

    Args:
        max_width: 画布最大宽（像素）；非法 / 过小时回退 1280
        max_height: 画布最大高（像素）；非法 / 过小时回退 720

    Returns:
        str: 形如
        ``scale=w="min(iw,1280)":h="min(ih,720)":force_original_aspect_ratio=decrease:flags=bilinear``
    """
    width = _normalized_edge(max_width, _DEFAULT_MAX_WIDTH)
    height = _normalized_edge(max_height, _DEFAULT_MAX_HEIGHT)
    return (f'scale=w="min(iw,{width})":h="min(ih,{height})"'
            ':force_original_aspect_ratio=decrease:flags=bilinear')


def mpv_render_options(quality) -> dict[str, str]:
    """返回画质档位对应的 mpv 渲染属性（可直接 ``setattr`` 到播放器）。

    档位语义：

    * 原画：``scale=lanczos`` / ``dscale=mitchell``，关闭解码器快速模式与
      掉帧（``vd-lavc-fast=no`` / ``framedrop=no``），画质优先；
    * 标准：``scale=bicubic`` / ``dscale=bilinear``，允许 ``framedrop=decoder+vo``；
    * 流畅：``scale=bilinear`` + ``vd-lavc-fast=yes`` +
      ``vd-lavc-skiploopfilter=all`` + ``framedrop=decoder+vo``，流畅优先；
    * 智能代理：返回**流畅档的一套属性**（代理文件就绪时由页面切换播放源，
      代理未就绪前用流畅档兜底）。

    非法档位归一化为默认档位（智能代理 → 流畅属性）。返回值是拷贝，调用方
    修改它不会影响后续调用。

    Args:
        quality: 画质档位（非法值按 :func:`normalize_quality` 回退）

    Returns:
        dict[str, str]: mpv 属性名 → 属性值（值均为字符串，``yes`` / ``no``
        由 mpv 自行转成布尔值）
    """
    normalized = normalize_quality(quality)
    if normalized == QUALITY_SMART:
        normalized = QUALITY_SMOOTH
    return dict(_RENDER_OPTIONS[normalized])
