"""把「格式默认参数」与「界面参数」合并成最终的 :class:`ConvertOptions`。

背景
----
三条转换路径历史上不一致：

* GUI 单文件页：只取界面控件值，**不注入** core 为该格式准备的默认参数；
* GUI 批量对话框：``converter.get_default_opts(fmt, media_type)`` 作基线再覆盖界面值；
* TUI 单文件：同批量，取基线再覆盖。

结果就是「同一个文件，单文件页转」和「批量转」出来的结果不一样
（最典型：GIF 在单文件页保留原分辨率/原帧率，在批量里变成 480 宽 15fps）。

本模块负责把这条基线注入补到单文件页，语义与批量 / TUI 保持一致。

合并规则
--------
逐字段比较界面值与该字段在 :class:`ConvertOptions` 里的**默认值**：

* 界面值 **等于默认值** → 视为「用户没设置过」，采用基线值；
* 界面值 **不等于默认值** → 用户显式设置过，采用界面值（基线让位）。

``ConvertOptions`` 的默认可视为"三态"中的空值（比如 ``quality=None``、
``codec=''``、``width=None``），因此这条规则不会把"用户显式选择的默认值"
误判成未设置——界面层本来就只在用户改动后才写入非默认值
（参见 ``ParamPanel._quality_user_set``）。

已知限制
--------
无法用"显式把某字段设成与 ``ConvertOptions()`` 默认相同的值"来压掉基线。
例如 GIF 的 ``width=480`` 基线，用户在界面上选「原图」也拿不回原始尺寸。
这与批量对话框、TUI 今天的行为一致，属于既有产品语义而非本模块引入。
"""
from dataclasses import fields
from typing import Optional

from core.options import ConvertOptions


def merge_options(
    baseline: Optional[ConvertOptions],
    override: Optional[ConvertOptions],
) -> ConvertOptions:
    """把格式基线合并到界面参数上，返回新的 :class:`ConvertOptions`。

    Args:
        baseline: 该输出格式的默认参数（``converter.get_default_opts()`` 的返回值）；
            为 ``None`` 时直接返回 ``override`` 的副本语义（等价于不注入）。
        override: 界面控件收集到的参数。

    Returns:
        合并后的新对象（不修改传入的任一对象）。合并结果重新经
        :class:`ConvertOptions` 构造，字段会再走一遍与 ``__post_init__``
        相同的收敛校验（旧实现用 ``setattr`` 直接写入，绕过校验）。
    """
    if override is None:
        return baseline if baseline is not None else ConvertOptions()
    if baseline is None:
        return override

    defaults = ConvertOptions()
    values = {}
    for field_info in fields(ConvertOptions):
        name = field_info.name
        value = getattr(override, name)
        base_value = getattr(baseline, name)
        default_value = getattr(defaults, name)
        if value == default_value and base_value != default_value:
            values[name] = base_value
        else:
            values[name] = value
    return ConvertOptions(**values)
