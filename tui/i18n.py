#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""TUI 中英双语国际化（i18n）

模板参考 ``D:\\局域网扫描\\src\\utils\\i18n.py``，本模块只服务于 TUI 层，
不改变 ``core/`` 与 ``gui/``（GUI 仍为中文文案）。

语言解析优先级（从高到低）：

1. 环境变量 ``MEDIACONVERTER_LANG``（``zh`` / ``en``）；
2. 调用方显式传入的配置值（``zh`` / ``en`` / ``auto``）；
3. 操作系统界面语言（统一走 :func:`core.platform_compat.user_language`：
   Windows API / macOS ``defaults`` / POSIX 环境变量）；
4. 兜底英文。

用法::

    from tui.i18n import t

    self.notify(t('转换完成', 'Conversion complete'))
    t('已转换 {n} 个文件', '{n} file(s) converted', n=3)
"""

import locale
import os
from typing import Optional

# 当前支持的语言；新增语言时需要补齐 TUI 内所有成对文案
SUPPORTED_LANGUAGES = ('zh', 'en')

# 无法识别系统语言时的默认语言（英文面向更广泛的用户）
DEFAULT_LANGUAGE = 'en'

# 显式指定 TUI 语言的环境变量（优先级最高，便于测试与脚本固定界面语言）
LANGUAGE_ENV = 'MEDIACONVERTER_LANG'

# 当前生效语言；None 表示尚未解析
_current_language: Optional[str] = None


def _normalize_language(value: object) -> Optional[str]:
    """
    把语言标识归一化为受支持的语言代码

    支持 ``zh`` / ``zh-CN`` / ``zh_CN.UTF-8`` / ``en_US`` 等常见写法；
    非中文一律归为英文（当前只提供中英两种文案）。

    Args:
        value: 原始语言标识（环境变量、配置值或 locale 文本）

    Returns:
        Optional[str]: ``'zh'`` / ``'en'``；空值返回 None
    """
    if value is None:
        return None

    text = str(value).strip().lower()
    if not text:
        return None

    # 去掉编码、修饰符，只保留语言主标签：zh_CN.UTF-8 -> zh
    primary = text.replace('-', '_').split('.')[0].split('_')[0].split(':')[0]
    # locale.getlocale() 在 Windows 上返回 "Chinese (Simplified)_China" 这类文本
    token = primary.split('(')[0].strip()
    if token in ('zh', 'chinese', 'zho', 'chi'):
        return 'zh'
    if token in ('en', 'english', 'eng'):
        return 'en'
    return 'en'


def _detect_windows_language() -> Optional[str]:
    """
    读取 Windows 系统界面语言的主语言 ID

    ``ctypes`` 在函数内局部 import：冻结打包时不必让分析器处理
    ``ctypes.windll``（非 Windows 上也没有 ``windll`` 属性），同时避免模块
    顶层把 ``ctypes`` 误判成依赖。

    Returns:
        Optional[str]: ``'zh'`` / ``'en'``；接口不可用时返回 None
    """
    try:
        import ctypes

        langid = ctypes.windll.kernel32.GetUserDefaultUILanguage()  # type: ignore[attr-defined]
    except (AttributeError, OSError, ImportError):
        return None

    # LANGID 低 10 位为主语言 ID，0x04 表示中文（简繁均为 0x04）
    primary = langid & 0x3FF
    return 'zh' if primary == 0x04 else 'en'


def _detect_platform_language() -> Optional[str]:
    """
    用 :mod:`core.platform_compat` 探测系统界面语言（三平台统一入口）

    ``user_language()`` 已封装 Windows ``GetUserDefaultUILanguage``、macOS
    ``defaults read -g AppleLocale`` 与 POSIX 的 ``LANG`` / ``LC_ALL`` 等环境
    变量，因此 TUI 不必自己判断平台。

    Returns:
        Optional[str]: ``'zh'`` / ``'en'``；不可用时返回 None
    """
    try:
        from core.platform_compat import user_language

        return _normalize_language(user_language())
    except (ImportError, AttributeError, OSError, ValueError):
        return None


def _detect_locale_environment() -> Optional[str]:
    """
    按 POSIX 环境变量与 locale 模块推断系统语言

    Returns:
        Optional[str]: ``'zh'`` / ``'en'``；无法判断时返回 None
    """
    for name in ('LANGUAGE', 'LC_ALL', 'LC_MESSAGES', 'LANG'):
        raw = os.environ.get(name)
        if not raw:
            continue
        # LANGUAGE 可能是 "zh_CN:en" 这样的候选列表，取第一个
        language = _normalize_language(raw.split(':')[0])
        if language:
            return language

    try:
        locale_name = locale.getlocale()[0] or ''
    except (ValueError, TypeError):
        locale_name = ''

    return _normalize_language(locale_name) if locale_name else None


def detect_system_language() -> str:
    """
    检测操作系统界面语言

    优先用 :func:`core.platform_compat.user_language`（Windows API / macOS
    ``defaults`` / POSIX 环境变量）；探测失败时退回本模块的 locale 解析，
    最后兜底 :data:`DEFAULT_LANGUAGE`。

    Returns:
        str: ``'zh'`` 或 ``'en'``（无法识别时返回 :data:`DEFAULT_LANGUAGE`）
    """
    detected = _detect_platform_language()
    if detected:
        return detected

    if os.name == 'nt':
        detected = _detect_windows_language()
        if detected:
            return detected

    detected = _detect_locale_environment()
    return detected or DEFAULT_LANGUAGE


def configure_language(value: Optional[str] = None) -> str:
    """
    解析并设置 TUI 当前语言

    优先级：``MEDIACONVERTER_LANG`` > 显式传入的配置值 > 系统语言。
    ``value`` 为 ``auto`` / 空值时表示跟随系统。

    Args:
        value: 配置项取值（``auto`` / ``zh`` / ``en``）

    Returns:
        str: 生效后的语言代码
    """
    global _current_language

    for candidate in (os.environ.get(LANGUAGE_ENV), value):
        if candidate is None:
            continue
        text = str(candidate).strip().lower()
        if not text or text == 'auto':
            continue
        _current_language = _normalize_language(text) or DEFAULT_LANGUAGE
        return _current_language

    _current_language = detect_system_language()
    return _current_language


def get_language() -> str:
    """
    获取当前 TUI 语言（首次调用时自动解析）

    Returns:
        str: ``'zh'`` 或 ``'en'``
    """
    if _current_language is None:
        configure_language(None)
    return _current_language or DEFAULT_LANGUAGE


def set_language(value: Optional[str]) -> str:
    """
    显式切换 TUI 语言（供测试与脚本使用）

    Args:
        value: ``zh`` / ``en`` / ``auto``

    Returns:
        str: 切换后的语言代码
    """
    return configure_language(value)


def reset_language() -> None:
    """清除语言缓存，下次 :func:`get_language` 重新按环境/系统识别（测试用）"""
    global _current_language
    _current_language = None


def t(zh: str, en: str, **kwargs) -> str:
    """
    按当前语言返回成对文案

    Args:
        zh: 中文文案（可含 ``{name}`` 占位符）
        en: 英文文案（占位符需与中文一致）
        **kwargs: 格式化参数

    Returns:
        str: 当前语言的文案；占位符不匹配时退回未格式化文案
    """
    pattern = zh if get_language() == 'zh' else en
    if not kwargs:
        return pattern
    try:
        return pattern.format(**kwargs)
    except (KeyError, IndexError, ValueError):
        # 文案写错不应该让 TUI 崩溃
        return pattern


def is_chinese() -> bool:
    """
    当前是否为中文界面

    Returns:
        bool: True 表示中文
    """
    return get_language() == 'zh'
