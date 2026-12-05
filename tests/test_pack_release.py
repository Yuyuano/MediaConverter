import tempfile
import unittest
import zipfile
from pathlib import Path

from core.constants import APP_VERSION
from pack_release import PACKAGES, make_zip, normalize_version, package_name, pack


class TestPackReleaseNaming(unittest.TestCase):
    """发布包命名规则（CI 与 README「下载发布包」表格必须一致）。"""

    def test_package_name_matrix(self):
        expected = {
            'MediaConverter': 'MediaConverter-v5.5.1-full.zip',
            'MediaConverter-slim': 'MediaConverter-v5.5.1-slim.zip',
            'MediaConverterTUI': 'MediaConverterTUI-v5.5.1-full.zip',
            'MediaConverterTUI-slim': 'MediaConverterTUI-v5.5.1-slim.zip',
        }
        for folder, name in expected.items():
            self.assertEqual(package_name(folder, 'v5.5.1'), name)

    def test_unknown_folder_rejected(self):
        with self.assertRaises(KeyError):
            package_name('NotAProduct', 'v5.5.1')

    def test_normalize_version_adds_v_prefix(self):
        self.assertEqual(normalize_version('5.5.1'), 'v5.5.1')
        self.assertEqual(normalize_version('v5.5.1'), 'v5.5.1')
        self.assertEqual(normalize_version(None), f'v{APP_VERSION}')
        self.assertEqual(normalize_version(''), f'v{APP_VERSION}')


class TestPackReleasePacking(unittest.TestCase):
    """zip 内容：保留产物目录作为顶层前缀，文件内容原样保留。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)

    def _make_product(self, root: Path, folder: str, files: dict) -> Path:
        product = root / folder
        product.mkdir(parents=True)
        for rel, content in files.items():
            target = product / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding='utf-8')
        return product

    def test_make_zip_keeps_top_level_folder_and_content(self):
        product = self._make_product(self.tmp, 'MediaConverter', {
            'MediaConverter.exe': 'exe',
            '_internal/ffmpeg.exe': 'ffmpeg',
        })
        zip_path = self.tmp / 'out' / 'MediaConverter-v5.5.1-full.zip'

        make_zip(product, zip_path)

        self.assertTrue(zip_path.exists())
        with zipfile.ZipFile(zip_path) as zf:
            names = zf.namelist()
        # 顶层必须是产物目录本身（解压后得到 MediaConverter/ 目录）
        self.assertTrue(all(name.startswith('MediaConverter/') for name in names), names)
        self.assertIn('MediaConverter/MediaConverter.exe', names)
        self.assertIn('MediaConverter/_internal/ffmpeg.exe', names)
        with zipfile.ZipFile(zip_path) as zf:
            self.assertEqual(zf.read('MediaConverter/MediaConverter.exe'), b'exe')

    def test_pack_produces_all_four_zips(self):
        for folder, _template in PACKAGES:
            self._make_product(self.tmp, folder, {f'{folder}.exe': folder})
        dist = self.tmp / 'dist-release'

        produced = pack(self.tmp, dist, 'v9.9.9')

        self.assertEqual(len(produced), 4)
        self.assertEqual(
            sorted(p.name for p in produced),
            sorted([
                'MediaConverter-v9.9.9-full.zip',
                'MediaConverter-v9.9.9-slim.zip',
                'MediaConverterTUI-v9.9.9-full.zip',
                'MediaConverterTUI-v9.9.9-slim.zip',
            ]),
        )
        for path in produced:
            self.assertTrue(path.exists())
            self.assertGreater(path.stat().st_size, 0)

    def test_pack_missing_product_raises(self):
        self._make_product(self.tmp, 'MediaConverter', {'MediaConverter.exe': 'exe'})
        with self.assertRaises(FileNotFoundError):
            pack(self.tmp, self.tmp / 'dist-release', 'v9.9.9')


if __name__ == '__main__':
    unittest.main()
