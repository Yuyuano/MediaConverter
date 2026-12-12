"""视频池控件（gui/widgets/media_pool.py）测试（offscreen）。

覆盖去重（含 Windows 大小写差异）、信息回填后的两行文本、自定义拖拽 MIME
payload、文件对话框导入信号、资源管理器拖入解析，以及增删 / 空状态等行为。
不弹真实文件对话框（patch ``QFileDialog.getOpenFileNames``），不依赖 ffprobe。
"""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PyQt6.QtCore import QMimeData, QPoint, QPointF, QUrl, Qt  # noqa: E402
from PyQt6.QtGui import QDragEnterEvent, QDropEvent  # noqa: E402
from PyQt6.QtWidgets import QAbstractItemView, QApplication  # noqa: E402

from gui import design as D  # noqa: E402
from gui.widgets import media_pool  # noqa: E402
from gui.widgets.media_pool import (  # noqa: E402
    CLIP_DATA_ROLE, CLIP_MIME, MediaPool, payload_from_mime,
)
from gui.widgets.responsive import ElidedLabel  # noqa: E402

#: 当前文件系统是否大小写不敏感（Windows 为 True；Linux / macOS 的 normcase 不折叠大小写）
_CASE_INSENSITIVE_FS = os.path.normcase('A') == 'a'


class _Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(
            prefix='mediaconverter-media-pool-')
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)

        self.pool = MediaPool()
        self.addCleanup(self._destroy)
        self._files_added = []
        self.pool.files_added.connect(self._files_added.append)

    def _destroy(self):
        try:
            self.pool.hide()
            self.pool.deleteLater()
        except RuntimeError:
            pass

    # ── 工具 ──
    def _path(self, name: str) -> str:
        return str(self.dir / name)

    def _add(self, *names: str) -> list:
        paths = [self._path(name) for name in names]
        self.pool.add_paths(paths)
        return [os.path.abspath(path) for path in paths]

    def _show(self):
        self.pool.show()
        QApplication.processEvents()

    def _show_at(self, width: int):
        """按指定宽度显示面板（默认分栏 300px / 控件最小宽度 260px）。"""
        self.pool.resize(width, 360)
        self.pool.show()
        QApplication.processEvents()

    def _item(self, row: int = 0):
        return self.pool.list_widget.item(row)

    def _item_widget(self, row: int = 0):
        return self.pool.list_widget.itemWidget(self._item(row))

    @staticmethod
    def _drag_enter_event(mime: QMimeData) -> QDragEnterEvent:
        return QDragEnterEvent(
            QPoint(4, 4), Qt.DropAction.CopyAction, mime,
            Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)

    @staticmethod
    def _drop_event(mime: QMimeData) -> QDropEvent:
        return QDropEvent(
            QPointF(4.0, 4.0), Qt.DropAction.CopyAction, mime,
            Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)


class TestAddPaths(_Base):

    def test_add_paths_returns_new_count(self):
        path = self._path('a.mp4')
        self.assertEqual(self.pool.add_paths([path]), 1)
        self.assertEqual(self.pool.add_paths([path]), 0)
        self.assertEqual(self.pool.count(), 1)
        self.assertEqual(self.pool.paths(), [os.path.abspath(path)])

    def test_same_path_twice_in_one_call_dedupes(self):
        path = self._path('a.mp4')
        self.assertEqual(self.pool.add_paths([path, path]), 1)
        self.assertEqual(self.pool.count(), 1)

    def test_case_variant_is_duplicate_on_windows(self):
        upper = self._path('Clip.MP4')
        lower = self._path('clip.mp4')
        added = self.pool.add_paths([upper, lower])
        if _CASE_INSENSITIVE_FS:
            self.assertEqual(added, 1)
            self.assertEqual(self.pool.paths(), [os.path.abspath(upper)])
        else:
            self.assertEqual(added, 2)

    def test_ignores_empty_and_non_video_paths(self):
        video = self._path('ok.mp4')
        self.assertEqual(
            self.pool.add_paths(['', '   ', self._path('note.txt'),
                                 str(self.dir)]), 0)
        self.assertEqual(self.pool.count(), 0)
        self.assertEqual(self.pool.add_paths([video]), 1)

    def test_accepts_uppercase_extension(self):
        self.assertEqual(self.pool.add_paths([self._path('UPPER.MKV')]), 1)
        self.assertEqual(self.pool.count(), 1)

    def test_missing_file_is_still_pooled(self):
        """池子只收集路径；读取失败由页面 set_clip_info(valid=False) 反馈。"""
        missing = self._path('not-created.mp4')
        self.assertEqual(self.pool.add_paths([missing]), 1)
        self.assertEqual(self._item_widget().info_label.text(), '时长 读取中…')

    def test_add_paths_is_silent(self):
        self.pool.add_paths([self._path('a.mp4')])
        self.assertEqual(self._files_added, [])


class TestClipInfo(_Base):

    def test_duration_and_ready_status(self):
        path = self._add('clip.mp4')[0]
        self.pool.set_clip_info(path, 65.5)
        widget = self._item_widget()
        self.assertIn('时长 01:05.500', widget.info_label.text())
        self.assertIn('就绪', widget.info_label.text())
        self.assertAlmostEqual(
            self._item().data(CLIP_DATA_ROLE)['duration'], 65.5)

    def test_unknown_duration_shows_loading(self):
        self._add('clip.mp4')
        self.assertEqual(self._item_widget().info_label.text(), '时长 读取中…')

    def test_invalid_shows_unreadable(self):
        path = self._add('broken.mp4')[0]
        self.pool.set_clip_info(path, 0, valid=False)
        text = self._item_widget().info_label.text()
        self.assertIn('无法读取', text)
        self.assertIs(self._item().data(CLIP_DATA_ROLE)['valid'], False)

    def test_info_fields_are_stored(self):
        path = self._add('clip.mp4')[0]
        self.pool.set_clip_info(path, 12.5, width=1920, height=1080,
                                fps=29.97, has_audio=True)
        data = self._item().data(CLIP_DATA_ROLE)
        self.assertEqual(data['width'], 1920)
        self.assertEqual(data['height'], 1080)
        self.assertAlmostEqual(data['fps'], 29.97)
        self.assertIs(data['has_audio'], True)

    def test_resolution_is_shown_when_known(self):
        """回填分辨率后信息行带上 1920×1080；未知时不能瞎写。"""
        path = self._add('clip.mp4')[0]
        self.pool.set_clip_info(path, 12.5, width=1920, height=1080)
        self.assertEqual(self._item_widget().info_label.text(),
                         '时长 00:12.500 · 1920×1080 · 就绪')
        self.pool.set_clip_info(path, 12.5, width=0, height=0)
        self.assertNotIn('×', self._item_widget().info_label.text())

    def test_item_tooltip_contains_full_name_path_and_info(self):
        name = '一个比较长的中文视频文件名_最终版_converted.MKV'
        path = self._add(name)[0]
        self.pool.set_clip_info(path, 3725.5, width=1920, height=1080)
        item = self._item()
        tooltip = item.toolTip()
        self.assertIn(name, tooltip)          # 完整文件名，不受省略影响
        self.assertIn(path, tooltip)          # 绝对路径
        self.assertIn('1:02:05.500', tooltip)
        self.assertIn('1920×1080', tooltip)

    def test_negative_or_invalid_duration_falls_back_to_unknown(self):
        path = self._add('clip.mp4')[0]
        self.pool.set_clip_info(path, -3)
        self.assertEqual(self._item().data(CLIP_DATA_ROLE)['duration'], 0.0)
        self.assertIn('读取中', self._item_widget().info_label.text())
        self.pool.set_clip_info(path, None)
        self.assertEqual(self._item().data(CLIP_DATA_ROLE)['duration'], 0.0)

    def test_unknown_path_is_ignored(self):
        self._add('clip.mp4')
        self.pool.set_clip_info(self._path('other.mp4'), 10)
        self.assertEqual(self.pool.count(), 1)
        self.assertEqual(self._item_widget().info_label.text(), '时长 读取中…')

    def test_long_duration_uses_hours(self):
        path = self._add('long.mp4')[0]
        self.pool.set_clip_info(path, 3725.5)      # 1:02:05.500
        self.assertIn('1:02:05.500',
                      self._item_widget().info_label.text())


class TestMimeData(_Base):

    def test_payload_has_source_and_known_info(self):
        path = self._add('clip 中文.mp4')[0]
        self.pool.set_clip_info(path, 12.25, width=1920, height=1080,
                                fps=29.97, has_audio=False)
        mime = self.pool.list_widget.mimeData([self._item()])
        self.assertTrue(mime.hasFormat(CLIP_MIME))

        payload = json.loads(bytes(mime.data(CLIP_MIME)).decode('utf-8'))
        self.assertEqual(payload['source'], path)
        self.assertAlmostEqual(payload['duration'], 12.25)
        self.assertEqual(payload['width'], 1920)
        self.assertEqual(payload['height'], 1080)
        self.assertAlmostEqual(payload['fps'], 29.97)
        self.assertIs(payload['has_audio'], False)

    def test_payload_omits_unknown_info(self):
        self._add('clip.mp4')
        mime = self.pool.list_widget.mimeData([self._item()])
        payload = json.loads(bytes(mime.data(CLIP_MIME)).decode('utf-8'))
        self.assertEqual(set(payload), {'source'})

    def test_mime_attaches_file_uri_list(self):
        path = self._add('clip.mp4')[0]
        mime = self.pool.list_widget.mimeData([self._item()])
        self.assertTrue(mime.hasUrls())
        self.assertEqual(mime.urls()[0].toLocalFile(),
                         QUrl.fromLocalFile(path).toLocalFile())
        # 自定义 MIME 不能被 uri-list 覆盖
        self.assertTrue(mime.hasFormat(CLIP_MIME))

    def test_empty_items_returns_empty_mime(self):
        mime = self.pool.list_widget.mimeData([])
        self.assertFalse(mime.hasFormat(CLIP_MIME))

    def test_payload_from_mime_handles_missing_or_broken(self):
        self.assertEqual(payload_from_mime(None), {})
        self.assertEqual(payload_from_mime(QMimeData()), {})
        broken = QMimeData()
        broken.setData(CLIP_MIME, b'not-json')
        self.assertEqual(payload_from_mime(broken), {})


class TestPathsFromMime(_Base):

    def test_uri_list_keeps_only_video_files(self):
        mime = QMimeData()
        mime.setUrls([
            QUrl.fromLocalFile(self._path('a.mp4')),
            QUrl.fromLocalFile(self._path('note.txt')),
            QUrl.fromLocalFile(self._path('b.mkv')),
        ])
        paths = MediaPool._paths_from_mime(mime)
        self.assertEqual([Path(path).name.lower() for path in paths],
                         ['a.mp4', 'b.mkv'])

    def test_uri_list_dedupes(self):
        url = QUrl.fromLocalFile(self._path('a.mp4'))
        mime = QMimeData()
        mime.setUrls([url, url])
        self.assertEqual(len(MediaPool._paths_from_mime(mime)), 1)

    def test_clip_mime_source_is_used(self):
        path = self._path('a.mp4')
        mime = QMimeData()
        mime.setData(CLIP_MIME, json.dumps(
            {'source': path}, ensure_ascii=False).encode('utf-8'))
        self.assertEqual(MediaPool._paths_from_mime(mime), [path])

    def test_broken_clip_mime_falls_back_to_uri_list(self):
        mime = QMimeData()
        mime.setData(CLIP_MIME, b'{broken')
        mime.setUrls([QUrl.fromLocalFile(self._path('fallback.mp4'))])
        paths = MediaPool._paths_from_mime(mime)
        self.assertEqual([Path(path).name for path in paths], ['fallback.mp4'])

    def test_no_mime_or_plain_text_returns_empty(self):
        self.assertEqual(MediaPool._paths_from_mime(None), [])
        mime = QMimeData()
        mime.setText('C:\\videos\\a.mp4')
        self.assertEqual(MediaPool._paths_from_mime(mime), [])


class TestImportButton(_Base):

    def test_add_button_emits_new_paths(self):
        path = self._path('a.mp4')
        with patch.object(media_pool.QFileDialog, 'getOpenFileNames',
                          return_value=([path], '')):
            self.pool.btn_add.click()
        self.assertEqual(self._files_added, [[os.path.abspath(path)]])
        self.assertEqual(self.pool.count(), 1)

    def test_add_button_cancel_does_nothing(self):
        with patch.object(media_pool.QFileDialog, 'getOpenFileNames',
                          return_value=([], '')):
            self.pool.btn_add.click()
        self.assertEqual(self._files_added, [])
        self.assertEqual(self.pool.count(), 0)

    def test_add_button_filters_non_video(self):
        video = self._path('a.mp4')
        with patch.object(media_pool.QFileDialog, 'getOpenFileNames',
                          return_value=([video, self._path('note.txt')], '')):
            self.pool.btn_add.click()
        self.assertEqual(self._files_added, [[os.path.abspath(video)]])
        self.assertEqual(self.pool.count(), 1)

    def test_add_button_duplicate_does_not_emit_again(self):
        path = self._path('a.mp4')
        with patch.object(media_pool.QFileDialog, 'getOpenFileNames',
                          return_value=([path], '')):
            self.pool.btn_add.click()
            self.pool.btn_add.click()
        self.assertEqual(len(self._files_added), 1)
        self.assertEqual(self.pool.count(), 1)


class TestRemoveAndSelection(_Base):

    def test_paths_count_selected_path(self):
        paths = self._add('a.mp4', 'b.mkv')
        self.assertEqual(self.pool.count(), 2)
        self.assertEqual(self.pool.paths(), paths)
        self.assertEqual(self.pool.selected_path(), '')

        self.pool.list_widget.setCurrentRow(1)
        QApplication.processEvents()
        self.assertEqual(self.pool.selected_path(), paths[1])

        self.pool.list_widget.clearSelection()
        QApplication.processEvents()
        self.assertEqual(self.pool.selected_path(), '')

    def test_selection_changed_signal(self):
        paths = self._add('a.mp4', 'b.mkv')
        seen = []
        self.pool.selection_changed.connect(seen.append)
        self.pool.list_widget.setCurrentRow(0)
        self.assertEqual(seen[-1], paths[0])
        self.pool.list_widget.clearSelection()
        self.assertEqual(seen[-1], '')

    def test_remove_selected(self):
        paths = self._add('a.mp4', 'b.mp4', 'c.mp4')
        self._show()
        self.pool.list_widget.setCurrentRow(1)
        removed = self.pool.remove_selected()
        self.assertEqual(removed, [paths[1]])
        self.assertEqual(self.pool.count(), 2)
        self.assertEqual(self.pool.paths(), [paths[0], paths[2]])
        self.assertEqual(self.pool.selected_path(), '')

    def test_remove_without_selection_returns_empty(self):
        paths = self._add('a.mp4')
        self.assertEqual(self.pool.remove_selected(), [])
        self.assertEqual(self.pool.paths(), paths)

    def test_clear_resets_pool(self):
        self._add('a.mp4', 'b.mp4')
        seen = []
        self.pool.selection_changed.connect(seen.append)
        self.pool.clear()
        self.assertEqual(self.pool.count(), 0)
        self.assertEqual(self.pool.paths(), [])
        self.assertEqual(seen, [''])
        self.assertFalse(self.pool.btn_clear.isEnabled())

    def test_clip_activated_on_double_click(self):
        path = self._add('a.mp4')[0]
        seen = []
        self.pool.clip_activated.connect(seen.append)
        self.pool.list_widget.itemDoubleClicked.emit(self._item())
        self.assertEqual(seen, [path])


class TestEmptyStateAndLayout(_Base):

    def test_empty_state_toggles(self):
        self._show()
        self.assertTrue(self.pool.empty_label.isVisible())
        self.assertFalse(self.pool.list_widget.isVisible())

        self._add('a.mp4')
        QApplication.processEvents()
        self.assertFalse(self.pool.empty_label.isVisible())
        self.assertTrue(self.pool.list_widget.isVisible())

        self.pool.clear()
        QApplication.processEvents()
        self.assertTrue(self.pool.empty_label.isVisible())
        self.assertFalse(self.pool.list_widget.isVisible())

    def test_empty_label_uses_dialog_hint_style(self):
        self.assertEqual(self.pool.empty_label.objectName(), 'dialogHint')
        self.assertTrue(self.pool.empty_label.wordWrap())
        self.assertTrue(self.pool.empty_label.alignment()
                        & Qt.AlignmentFlag.AlignCenter)

    def test_button_enabled_state(self):
        self._show()
        self.assertFalse(self.pool.btn_clear.isEnabled())
        self.assertFalse(self.pool.btn_remove.isEnabled())

        self._add('a.mp4')
        self.assertTrue(self.pool.btn_clear.isEnabled())
        self.assertFalse(self.pool.btn_remove.isEnabled())

        self.pool.list_widget.setCurrentRow(0)
        self.assertTrue(self.pool.btn_remove.isEnabled())
        self.pool.remove_selected()
        self.assertFalse(self.pool.btn_remove.isEnabled())
        self.assertFalse(self.pool.btn_clear.isEnabled())

    def test_item_widget_is_two_line(self):
        self._add('clip.mp4')
        widget = self._item_widget()
        self.assertEqual(widget.name_label.fullText(), 'clip.mp4')
        self.assertEqual(widget.name_label.objectName(), 'fileName')
        self.assertEqual(widget.info_label.objectName(), 'fileInfo')
        self.assertIsInstance(widget.name_label, ElidedLabel)
        self.assertIsInstance(widget.info_label, ElidedLabel)
        self.assertEqual(widget.name_label.toolTip(), 'clip.mp4')
        self.assertGreaterEqual(self._item().sizeHint().height(), D.H_BUTTON)

    def test_object_names_and_min_width(self):
        self.assertEqual(self.pool.objectName(), 'mediaPool')
        self.assertEqual(self.pool.list_widget.objectName(), 'mediaPoolList')
        self.assertEqual(self.pool.minimumWidth(), D.POOL_MIN_W)
        self.assertEqual(media_pool.POOL_MIN_WIDTH, D.POOL_MIN_W)
        self.assertGreater(self.pool.sizeHint().width(), 0)
        self.assertGreater(self.pool.sizeHint().height(), 0)

    def test_drag_source_configuration(self):
        self.assertTrue(self.pool.list_widget.dragEnabled())
        self.assertEqual(self.pool.list_widget.dragDropMode(),
                         QAbstractItemView.DragDropMode.DragOnly)
        self.assertTrue(self.pool.acceptDrops())


class TestPoolWidthConstraints(_Base):
    """260px 最小面板（Card 内容区 228px）下按钮行 / 空状态都不能被裁切。

    回归：按钮曾是「添加视频 / 移除 / 清空」+ ``QHBoxLayout``，按钮行把控件
    最小尺寸撑到 288px，页面分栏给 220px 时「添加视频」被裁成「动视」。
    现在改为短文案 + ``ResponsiveGrid``（等宽折行，最小尺寸不索取宽度）。

    分栏默认宽度从 220px 提到 300px 后，再回归「文件名 / 信息行被省略」
    的问题（见 :class:`TestItemTextDisplay`）。
    """

    _LABELS = ['添加', '移除', '清空']
    _TOOLTIPS = ['添加视频到池', '移除所选', '清空视频池']

    def _buttons(self) -> list:
        return [self.pool.btn_add, self.pool.btn_remove, self.pool.btn_clear]

    def _content_width(self) -> int:
        """Card 内边距之后按钮行 / 列表可用的宽度。"""
        return self.pool.card.width() - 2 * D.CARD_PADDING

    def _assert_buttons_not_clipped(self):
        toolbar = self.pool._toolbar
        self.assertGreater(toolbar.width(), 0)
        for button in self._buttons():
            # 每个按钮拿到的宽度不少于它自己的最小宽度（文字 + 内边距）
            self.assertGreaterEqual(button.width(),
                                    button.minimumSizeHint().width(),
                                    button.text())
            self.assertGreaterEqual(button.geometry().left(), 0)
            self.assertLessEqual(button.geometry().right(),
                                 toolbar.width() - 1)

    def test_button_labels_are_short_and_tooltipped(self):
        self.assertEqual([b.text() for b in self._buttons()], self._LABELS)
        self.assertEqual([b.toolTip() for b in self._buttons()], self._TOOLTIPS)
        for button in self._buttons():
            self.assertEqual(button.objectName(), 'ghostBtn')

    def test_minimum_size_hint_does_not_widen_splitter(self):
        # 页面池面板 260px（内容区 228px）：控件自身不能索取超过该宽度
        self.assertLessEqual(self.pool.minimumSizeHint().width(),
                             D.POOL_MIN_W - 2 * D.CARD_PADDING)

    def test_buttons_fit_in_default_panel(self):
        self._show_at(D.POOL_DEFAULT_W)
        self.assertEqual(self.pool.card.width(), D.POOL_DEFAULT_W)
        self.assertEqual(self._content_width(),
                         D.POOL_DEFAULT_W - 2 * D.CARD_PADDING)
        self._assert_buttons_not_clipped()
        self.assertEqual(self.pool._toolbar.width(), self._content_width())

    def test_buttons_fit_in_minimum_panel(self):
        self._show_at(media_pool.POOL_MIN_WIDTH)
        self.assertEqual(self.pool.width(), media_pool.POOL_MIN_WIDTH)
        self.assertEqual(self._content_width(),
                         media_pool.POOL_MIN_WIDTH - 2 * D.CARD_PADDING)
        self._assert_buttons_not_clipped()
        self.assertEqual(self.pool._toolbar.width(), self._content_width())

    def test_empty_hint_wraps_at_minimum_panel(self):
        self._show_at(D.POOL_MIN_W)
        label = self.pool.empty_label
        self.assertTrue(label.isVisible())
        self.assertTrue(label.wordWrap())
        # 不给面板提额外宽度要求，实际宽度即内容区宽度，长句靠换行而不是裁断
        self.assertGreaterEqual(label.width(), label.minimumSizeHint().width())
        self.assertEqual(label.width(), self._content_width())

    def test_long_file_name_has_no_horizontal_scrollbar(self):
        self._add('很长的视频文件名' * 12 + '.mp4')
        self._show_at(D.POOL_MIN_W)
        self.assertEqual(self.pool.list_widget.horizontalScrollBar().maximum(), 0)
        self.assertEqual(self._item().sizeHint().width(), 0)


class TestItemTextDisplay(_Base):
    """条目文字显示：中文名 / 时长 / 分辨率不能被硬裁，省略时保留扩展名。"""

    def test_default_width_fits_typical_chinese_file_name(self):
        """用户报告的典型文件名（示例视频_converted.MKV）在默认分栏下完整显示。"""
        name = '示例视频_converted.MKV'
        self._add(name)
        self._show_at(D.POOL_DEFAULT_W)
        widget = self._item_widget()
        label = widget.name_label
        self.assertEqual(label.fullText(), name)
        # 标签拿到的宽度必须放得下整段文件名（而不是只剩十几个字符）
        self.assertGreaterEqual(
            label.width(), label.fontMetrics().horizontalAdvance(name),
            f'文件名被省略: width={label.width()}, '
            f'text={label.fontMetrics().horizontalAdvance(name)}')
        self.assertEqual(label.width(), widget.width() - 2 * D.SPACE_MD)

    def test_name_uses_middle_elision_so_extension_stays_visible(self):
        name = '非常非常长的视频文件名_最终版' * 4 + '.mkv'
        self._add(name)
        self._show_at(D.POOL_MIN_W)
        label = self._item_widget().name_label
        self.assertEqual(label.elide_mode(), Qt.TextElideMode.ElideMiddle)
        elided = label.fontMetrics().elidedText(
            label.fullText(), label.elide_mode(), label.width())
        self.assertTrue(elided.endswith('.mkv'),
                        f'中间省略后扩展名应保留: {elided!r}')

    def test_info_label_elides_instead_of_hard_clipping(self):
        """信息行用 ElidedLabel（右省略 + 悬停看全文），不再被 QLabel 硬裁。"""
        path = self._add('clip.mp4')[0]
        self.pool.set_clip_info(path, 3725.5, width=3840, height=2160)
        self._show_at(D.POOL_MIN_W)
        widget = self._item_widget()
        self.assertIsInstance(widget.info_label, ElidedLabel)
        self.assertEqual(widget.info_label.elide_mode(),
                         Qt.TextElideMode.ElideRight)
        self.assertEqual(widget.info_label.toolTip(),
                         widget.info_label.fullText())
        self.assertIn('1:02:05.500', widget.info_label.toolTip())
        self.assertIn('3840×2160', widget.info_label.toolTip())

    def test_item_tooltip_keeps_full_text_when_elided(self):
        name = '超长中文文件名用于确认悬停提示不丢信息' * 3 + '.mp4'
        path = self._add(name)[0]
        self._show_at(D.POOL_MIN_W)
        tooltip = self._item().toolTip()
        self.assertIn(name, tooltip)
        self.assertIn(path, tooltip)
        self.assertIn('时长 读取中…', tooltip)


class TestItemVerticalLayout(_Base):
    """回归：QSS ``QListWidget::item`` 的 padding 会压扁 ``setItemWidget`` 条目，
    导致两行文字上下被裁。``#mediaPoolList::item`` 必须取消 padding，内边距由
    条目控件自己控制。"""

    def _apply_theme(self):
        from gui.theme import ThemeManager
        theme = ThemeManager(self.app, Path(__file__).resolve().parent.parent)
        self.pool.setStyleSheet(theme.qss_text())
        self.pool.ensurePolished()

    def test_two_line_item_keeps_full_height_with_theme(self):
        self._apply_theme()
        self._add('示例视频_converted.MKV')
        self._show_at(D.POOL_DEFAULT_W)
        widget = self._item_widget()
        name, info = widget.name_label, widget.info_label
        self.assertGreaterEqual(name.height(), name.sizeHint().height(),
                                f'文件名被上下裁断: {name.geometry()}')
        self.assertGreaterEqual(info.height(), info.sizeHint().height(),
                                f'信息行被上下裁断: {info.geometry()}')
        expected = (2 * D.SPACE_SM + name.sizeHint().height()
                    + D.SPACE_XS + info.sizeHint().height())
        self.assertGreaterEqual(widget.height(), expected,
                                f'条目控件被压扁: {widget.geometry()}')
        self.assertGreaterEqual(self._item().sizeHint().height(), expected)

    def test_scoped_qss_removes_list_item_padding(self):
        """池列表的 QSS 必须显式取消 item padding（否则条目高度被吃 16px）。"""
        qss = (Path(__file__).resolve().parent.parent
               / 'gui' / 'styles' / 'material.qss').read_text(encoding='utf-8')
        self.assertIn('QListWidget#mediaPoolList::item', qss)
        block = qss.split('QListWidget#mediaPoolList::item', 1)[1]
        block = block.split('}', 1)[0]
        self.assertIn('padding: 0', block)


class TestDropEvents(_Base):

    def test_drag_enter_accepts_video_only(self):
        video = QMimeData()
        video.setUrls([QUrl.fromLocalFile(self._path('a.mp4'))])
        event = self._drag_enter_event(video)
        self.pool.dragEnterEvent(event)
        self.assertTrue(event.isAccepted())

        text_mime = QMimeData()
        text_mime.setUrls([QUrl.fromLocalFile(self._path('note.txt'))])
        rejected = self._drag_enter_event(text_mime)
        self.pool.dragEnterEvent(rejected)
        self.assertFalse(rejected.isAccepted())

    def test_drop_video_adds_and_emits(self):
        path = self._path('dropped.mp4')
        mime = QMimeData()
        mime.setUrls([QUrl.fromLocalFile(path)])
        event = self._drop_event(mime)
        self.pool.dropEvent(event)
        self.assertTrue(event.isAccepted())
        self.assertEqual(self._files_added, [[os.path.abspath(path)]])
        self.assertEqual(self.pool.count(), 1)

    def test_drop_non_video_is_ignored(self):
        mime = QMimeData()
        mime.setUrls([QUrl.fromLocalFile(self._path('note.txt'))])
        event = self._drop_event(mime)
        self.pool.dropEvent(event)
        self.assertFalse(event.isAccepted())
        self.assertEqual(self._files_added, [])
        self.assertEqual(self.pool.count(), 0)

    def test_drop_duplicate_does_not_emit(self):
        path = self._add('a.mp4')[0]
        self._files_added.clear()
        mime = QMimeData()
        mime.setUrls([QUrl.fromLocalFile(path)])
        event = self._drop_event(mime)
        self.pool.dropEvent(event)
        self.assertEqual(self._files_added, [])
        self.assertEqual(self.pool.count(), 1)


if __name__ == '__main__':
    unittest.main()