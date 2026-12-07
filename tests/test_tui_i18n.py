#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""TUI 双语（i18n）测试"""

import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

from core import platform_compat as pc  # noqa: E402
from tui import i18n  # noqa: E402


class TestTuiI18n(unittest.TestCase):
    """t('中文', 'English') 的行为"""

    def setUp(self):
        os.environ.pop(i18n.LANGUAGE_ENV, None)
        i18n.reset_language()

    def tearDown(self):
        os.environ.pop(i18n.LANGUAGE_ENV, None)
        i18n.reset_language()

    def test_chinese(self):
        """中文界面返回中文文案"""
        i18n.set_language('zh')
        self.assertEqual(i18n.t('开始转换', 'Convert'), '开始转换')

    def test_english(self):
        """英文界面返回英文文案"""
        i18n.set_language('en')
        self.assertEqual(i18n.t('开始转换', 'Convert'), 'Convert')

    def test_format_kwargs(self):
        """支持 {name} 占位符格式化"""
        i18n.set_language('zh')
        self.assertEqual(
            i18n.t('已转换 {count} 个文件', '{count} file(s) converted', count=3),
            '已转换 3 个文件',
        )
        i18n.set_language('en')
        self.assertEqual(
            i18n.t('已转换 {count} 个文件', '{count} file(s) converted', count=3),
            '3 file(s) converted',
        )

    def test_bad_placeholder_falls_back(self):
        """占位符不匹配时退回未格式化文案，不抛异常"""
        i18n.set_language('zh')
        self.assertEqual(i18n.t('缺少 {missing}', 'missing {missing}', other=1), '缺少 {missing}')

    def test_env_variable_has_priority(self):
        """MEDIACONVERTER_LANG 优先于显式传入的配置值"""
        os.environ[i18n.LANGUAGE_ENV] = 'en'
        self.assertEqual(i18n.configure_language('zh'), 'en')
        os.environ[i18n.LANGUAGE_ENV] = 'zh'
        self.assertEqual(i18n.configure_language('en'), 'zh')

    def test_auto_follows_system(self):
        """auto 表示跟随系统语言，结果一定是受支持语言"""
        language = i18n.configure_language('auto')
        self.assertIn(language, i18n.SUPPORTED_LANGUAGES)

    def test_normalize_language_variants(self):
        """zh-CN / zh_CN.UTF-8 / English 等写法归一化"""
        self.assertEqual(i18n._normalize_language('zh-CN'), 'zh')
        self.assertEqual(i18n._normalize_language('zh_CN.UTF-8'), 'zh')
        self.assertEqual(i18n._normalize_language('en_US'), 'en')
        self.assertEqual(i18n._normalize_language('Chinese (Simplified)_China'), 'zh')
        self.assertIsNone(i18n._normalize_language(''))
        self.assertIsNone(i18n._normalize_language(None))

    def test_is_chinese(self):
        """is_chinese 与当前语言一致"""
        i18n.set_language('zh')
        self.assertTrue(i18n.is_chinese())
        i18n.set_language('en')
        self.assertFalse(i18n.is_chinese())


class TestSystemLanguageDetection(unittest.TestCase):
    """系统语言探测优先走 core.platform_compat（三平台统一）"""

    def setUp(self):
        os.environ.pop(i18n.LANGUAGE_ENV, None)
        i18n.reset_language()

    def tearDown(self):
        os.environ.pop(i18n.LANGUAGE_ENV, None)
        i18n.reset_language()

    def test_uses_platform_compat_user_language(self):
        """user_language() 说中文就是中文，不必自己判断平台"""
        with patch('core.platform_compat.user_language', return_value='zh'):
            self.assertEqual(i18n.detect_system_language(), 'zh')

    def test_platform_compat_english(self):
        with patch('core.platform_compat.user_language', return_value='en'):
            self.assertEqual(i18n.detect_system_language(), 'en')

    def test_locale_variants_normalized(self):
        """user_language 返回 zh-CN / en_US 等写法也能归一化"""
        with patch('core.platform_compat.user_language', return_value='zh-CN'):
            self.assertEqual(i18n.detect_system_language(), 'zh')
        with patch('core.platform_compat.user_language', return_value='en_US.UTF-8'):
            self.assertEqual(i18n.detect_system_language(), 'en')

    def test_falls_back_when_platform_helper_unavailable(self):
        """platform_compat 不可用时退回 locale 解析，结果始终受支持"""
        with patch('core.platform_compat.user_language',
                   side_effect=ImportError('boom')):
            detected = i18n.detect_system_language()
        self.assertIn(detected, i18n.SUPPORTED_LANGUAGES)

    def test_configure_auto_uses_detection(self):
        """auto / 未设置时跟随系统探测结果"""
        with patch('core.platform_compat.user_language', return_value='zh'):
            self.assertEqual(i18n.configure_language('auto'), 'zh')
        i18n.reset_language()
        with patch('core.platform_compat.user_language', return_value='en'):
            self.assertEqual(i18n.configure_language(None), 'en')

    def test_windows_api_helper_tolerates_missing_windll(self):
        """ctypes 局部 import：缺 windll（非 Windows）时返回 None 而不是崩溃"""
        with patch('ctypes.windll', create=True) as windll:
            windll.kernel32.GetUserDefaultUILanguage.side_effect = AttributeError('nope')
            self.assertIsNone(i18n._detect_windows_language())

    def test_ctypes_is_not_module_level_import(self):
        """ctypes 只在函数内 import（避免冻结打包把 windll 当成依赖）"""
        source = (ROOT / 'tui' / 'i18n.py').read_text(encoding='utf-8')
        module_level = source.split('def ', 1)[0]
        self.assertNotIn('import ctypes', module_level)
        self.assertIn('import ctypes', source)
        self.assertIn('platform_compat', source)


if __name__ == '__main__':
    unittest.main()
