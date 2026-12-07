"""参数预设模块测试：保存 / 覆盖 / 筛选 / 导入导出 / 损坏文件兜底。"""

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

from core import presets  # noqa: E402
from core.options import ConvertOptions  # noqa: E402


class TestPresetStore(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = Path(self._tmp.name) / 'presets.json'

    def test_save_and_load(self):
        record = presets.save_preset(
            'B站 1080p', 'video',
            ConvertOptions(width=1920, height=1080, quality=20,
                           rate_control='vbr', lookahead=16),
            output_format='mp4', path=self.path,
        )
        self.assertEqual(record['name'], 'B站 1080p')
        loaded = presets.load_presets(self.path)
        self.assertEqual(len(loaded), 1)
        self.assertEqual(loaded[0]['format'], 'mp4')
        self.assertEqual(loaded[0]['options']['width'], 1920)
        self.assertEqual(loaded[0]['options']['rate_control'], 'vbr')
        self.assertEqual(loaded[0]['options']['lookahead'], 16)
        # None 字段不落盘
        self.assertNotIn('bitrate', loaded[0]['options'])

    def test_save_same_name_overwrites_and_filters_by_type(self):
        presets.save_preset('方案', 'video', {'width': 1280}, path=self.path)
        presets.save_preset('方案', 'video', {'width': 1920}, path=self.path)
        presets.save_preset('方案', 'image', {'quality': 90}, path=self.path)
        video = presets.presets_for('video', path=self.path)
        image = presets.presets_for('image', path=self.path)
        self.assertEqual(len(video), 1)
        self.assertEqual(video[0]['options']['width'], 1920)
        self.assertEqual(len(image), 1)
        self.assertEqual(image[0]['options']['quality'], 90)

    def test_empty_name_rejected(self):
        with self.assertRaises(ValueError):
            presets.save_preset('   ', 'video', {}, path=self.path)

    def test_delete_preset(self):
        presets.save_preset('a', 'video', {}, path=self.path)
        presets.save_preset('b', 'video', {}, path=self.path)
        self.assertTrue(presets.delete_preset('a', 'video', path=self.path))
        self.assertEqual([item['name'] for item in presets.load_presets(self.path)],
                         ['b'])
        self.assertFalse(presets.delete_preset('missing', path=self.path))

    def test_export_and_import_roundtrip(self):
        presets.save_preset('便携', 'video', {'quality': 23}, 'mp4', self.path)
        export_path = Path(self._tmp.name) / 'export.json'
        presets.export_presets(export_path, path=self.path)
        payload = json.loads(export_path.read_text(encoding='utf-8'))
        self.assertEqual(payload['presets'][0]['name'], '便携')

        another = Path(self._tmp.name) / 'another.json'
        imported, skipped = presets.import_presets(export_path, path=another)
        self.assertEqual((imported, skipped), (1, 0))
        loaded = presets.load_presets(another)
        self.assertEqual(loaded[0]['options']['quality'], 23)
        # 再次导入同名预设视为覆盖，不产生重复
        imported, skipped = presets.import_presets(export_path, path=another)
        self.assertEqual((imported, skipped), (1, 0))
        self.assertEqual(len(presets.load_presets(another)), 1)

    def test_import_accepts_bare_list_and_skips_invalid(self):
        source = Path(self._tmp.name) / 'in.json'
        source.write_text(json.dumps([
            {'name': 'ok', 'media_type': 'audio', 'options': {'audio_codec': 'aac'}},
            {'name': '', 'options': {}},
            'not-an-object',
        ]), encoding='utf-8')
        imported, skipped = presets.import_presets(source, path=self.path)
        self.assertEqual((imported, skipped), (1, 2))

    def test_corrupt_file_falls_back_to_empty(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text('{ not json', encoding='utf-8')
        self.assertEqual(presets.load_presets(self.path), [])
        self.assertIsNone(presets.find_preset('x', path=self.path))

    def test_find_preset_case_insensitive(self):
        presets.save_preset('MyPreset', 'video', {'quality': 20}, path=self.path)
        self.assertIsNotNone(presets.find_preset('mypreset', 'video', path=self.path))
        self.assertIsNone(presets.find_preset('mypreset', 'audio', path=self.path))

    def test_options_to_dict_drops_unknown_and_empty(self):
        cleaned = presets.options_to_dict({
            'width': 1920, 'height': None, 'bitrate': '  ',
            'unknown': 1, 'extra_args': [],
        })
        self.assertEqual(cleaned, {'width': 1920})


if __name__ == '__main__':
    unittest.main()
