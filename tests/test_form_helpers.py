"""form_helpers 拆分回归测试：通用件外移后，既有引用与行为都不能变。

`gui/widgets/param_panel.py` 曾自带 6 个通用构造工具与 CollapsibleSection，
现外移到 `gui/widgets/form_helpers.py`；param_panel 保留同对象 re-export，
所以 `from gui.widgets.param_panel import CollapsibleSection` 等写法必须继续有效。
"""
import os
import unittest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PyQt6.QtWidgets import QApplication, QPushButton

from gui.widgets import form_helpers, param_panel

_MOVED_NAMES = (
    'CollapsibleSection',
    '_as_text',
    '_first_line',
    '_make_btn_grid',
    '_preset_btn',
    '_hint',
    '_field_label',
)


class TestFormHelpersReExport(unittest.TestCase):
    """外移件在 param_panel 里必须仍是同一个对象（引用不断、行为不变）。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_param_panel_reexports_same_objects(self):
        for name in _MOVED_NAMES:
            self.assertIs(getattr(param_panel, name), getattr(form_helpers, name), name)

    def test_private_helper_names_kept(self):
        """下划线命名保持不变（param_panel 内调用处无需改名）。"""
        for name in _MOVED_NAMES[1:]:
            self.assertTrue(name.startswith('_'), name)
            self.assertTrue(hasattr(form_helpers, name), name)


class TestFormHelpersBehaviour(unittest.TestCase):
    """被搬走的通用件行为保持不变。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_as_text_only_accepts_str(self):
        self.assertEqual(form_helpers._as_text('x'), 'x')
        self.assertEqual(form_helpers._as_text(None), '')
        self.assertEqual(form_helpers._as_text(123), '')

    def test_first_line_skips_blank_lines(self):
        self.assertEqual(form_helpers._first_line('\n \n 第一行 \n第二行'), '第一行')
        self.assertEqual(form_helpers._first_line(''), '')

    def test_make_btn_grid_places_buttons(self):
        buttons = [(key, QPushButton(key)) for key in 'abcd']
        grid = form_helpers._make_btn_grid(buttons, columns=3)
        self.assertEqual(grid.count(), 4)
        self.assertIs(grid.itemAtPosition(1, 0).widget(), buttons[3][1])

    def test_preset_btn_defaults(self):
        btn = form_helpers._preset_btn('中', '提示')
        self.assertTrue(btn.isCheckable())
        self.assertEqual(btn.objectName(), 'presetBtn')
        self.assertEqual(btn.toolTip(), '提示')

    def test_label_styles(self):
        self.assertEqual(form_helpers._field_label('宽').objectName(), 'fieldLabel')
        hint = form_helpers._hint('提示')
        self.assertEqual(hint.objectName(), 'dialogHint')
        self.assertTrue(hint.wordWrap())

    def test_collapsible_section_content_parented(self):
        section = form_helpers.CollapsibleSection('基础参数', expanded=True)
        self.assertIsNotNone(section.content.parent())
        self.assertFalse(section.content.isHidden())
        self.assertIs(section.content_layout, section._content_layout)
        self.assertTrue(callable(section.refresh_icons))


if __name__ == '__main__':
    unittest.main()
