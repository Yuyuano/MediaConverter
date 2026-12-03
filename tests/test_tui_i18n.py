#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""TUI 双语（i18n）测试"""

import os
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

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


if __name__ == '__main__':
    unittest.main()
