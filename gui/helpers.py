"""GUI 共用小工具：输出路径 / 输出目录解析 / PlainText 转义 / 命令预览。

这些逻辑此前在转换页、剪辑页、批量对话框、主窗口里各有一份；行为细节
（输出目录回退、PlainText、命令回显）集中在这里，避免修一处漏一处。
"""
from __future__ import annotations

import html
from pathlib import Path

from core import platform_compat as pc
from core.validators import validate_output_dir

#: 输出文件名冲突时最多尝试的后缀序号
MAX_UNIQUE_SUFFIX = 10000


def unique_path(path: str) -> str:
    """输出文件已存在时生成不冲突的 ``_1`` / ``_2`` 后缀。"""
    target = Path(path)
    if not target.exists():
        return str(target)
    for index in range(1, MAX_UNIQUE_SUFFIX):
        candidate = target.with_name(f"{target.stem}_{index}{target.suffix}")
        if not candidate.exists():
            return str(candidate)
    return str(target)


def escape_rich_text(text) -> str:
    """把用户可控文本转义成 AutoText 安全的纯文本。

    Qt 的 ``QMessageBox`` 静态方法、``QLabel`` 与 tooltip 默认走 AutoText /
    RichText：路径 / 文件名 / 水印里的 ``<b>``、``<img ...>`` 会被当富文本
    解析。对无法直接设为 PlainText 的调用点（静态对话框、tooltip），先转义
    再交给 Qt 渲染。
    """
    return html.escape(str(text), quote=False)


def format_command_preview(cmd) -> str:
    """命令预览文本：Windows 按空格加引号；POSIX 用 shlex（zsh 安全）规则。"""
    if pc.IS_WINDOWS:
        return ' '.join(f'"{arg}"' if ' ' in arg else arg for arg in cmd)
    return pc.shell_join(cmd)


def resolve_output_dir(text: str, source_file: str = '', *,
                       create: bool = False):
    """解析输出目录并（可选）创建；返回 ``(Path, fallback_reason)``。

    * 纯解析（``create=False``）不产生任何文件系统副作用，可安全用于输入 /
      参数变化时的输出预览刷新；
    * ``create=True`` 只用于真正开始导出 / 转换前：用户指定目录创建失败时
      回落到源文件目录，并把原因放进第二个返回值供状态栏提示；
    * 空串 / 「与源文件同目录」/ 非法目录（``validate_output_dir`` 拒绝）都
      回落到源文件所在目录。
    """
    cleaned = (text or '').strip()
    fallback = (Path(source_file).parent if source_file else Path.cwd())
    if not cleaned or cleaned == '与源文件同目录':
        return fallback, ''
    validated = validate_output_dir(cleaned)
    if not validated:
        return fallback, '无效的输出目录，使用源文件目录'
    directory = Path(validated)
    if create:
        try:
            directory.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            return fallback, f'无法创建输出目录，使用源文件目录: {exc}'
    return directory, ''
