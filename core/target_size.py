"""按目标文件大小反推视频码率（智能压缩的纯逻辑实现）。

从 ``gui/pages/convert_page.py`` 的内联算法抽离而来，GUI / TUI 共用，
不导入 PyQt 或任何界面模块。

经验参数来源
------------
* ``SIZE_OVERHEAD = 0.9``：容器封装开销与 x264 码率控制的偏差会让成品略大于
  "码率 × 时长"，按 90% 预算取值可让成品稳定落在目标大小以内（原 GUI
  内联算法中的 0.9 系数即此经验值）。
* ``MIN_VIDEO_KBPS = 64``：目标过小时解出的码率低到画面不可用，64k 是原实现
  沿用的硬下限；命中下限时由调用方提示"目标大小过小"。
* ``AUDIO_KBPS = 128``：智能压缩模式下固定的音频码率。
"""
import math

AUDIO_KBPS = 128
MIN_VIDEO_KBPS = 64
SIZE_OVERHEAD = 0.9


def target_size_to_bitrate(duration_seconds: float, target_mb: float,
                           audio_kbps: int = AUDIO_KBPS,
                           floor_kbps: int = MIN_VIDEO_KBPS) -> int:
    """按目标大小反推视频码率，返回 kbps 整数（已钳制到下限）。

    计算口径与原 GUI 内联算法逐位一致::

        target_bits = int((target_mb * 8 * 1024 * 1024) / duration * 0.9)
        bitrate_k = max(64, target_bits // 1024)

    ``audio_kbps`` 只声明音轨口径、不参与预算扣减：原算法把整份预算都算给
    视频轨，保持该行为才做到零行为改动。

    ``duration_seconds <= 0``（时长缺失 / 为 0 / 异常值）时不做除法，直接返回
    ``floor_kbps``：GUI 对 0 时长会先弹窗"无法获取视频时长"并返回、不会调用本
    函数；负数时长在原算法里会解出负码率并被下限钳到 64k，返回值与之一致。

    ``NaN`` / ``inf`` 等非有限输入（被篡改的预设 / 历史记录可携带）一律按
    「无法计算」返回 ``floor_kbps``，不再抛 ``ValueError`` / ``OverflowError``。
    """
    try:
        duration = float(duration_seconds)
        target = float(target_mb)
    except (TypeError, ValueError, OverflowError):
        return floor_kbps
    if not math.isfinite(duration) or not math.isfinite(target):
        return floor_kbps
    if duration <= 0:
        return floor_kbps
    raw_bits = (target * 8 * 1024 * 1024) / duration * SIZE_OVERHEAD
    if not math.isfinite(raw_bits):
        return floor_kbps
    target_bits = int(raw_bits)
    return max(floor_kbps, target_bits // 1024)
