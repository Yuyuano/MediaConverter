"""预览画质纯逻辑（core/preview_quality.py）测试：不依赖 Qt / libmpv。"""
import unittest

from core.preview_quality import (
    DEFAULT_QUALITY, QUALITY_LABELS, QUALITY_ORIGINAL, QUALITY_SMART,
    QUALITY_SMOOTH, QUALITY_STANDARD, QUALITY_VALUES, mpv_render_options,
    normalize_quality, preview_downscale_filter, smart_needs_proxy,
)

#: 默认降采样滤镜的完整字符串（mpv / FFmpeg 通用写法；双引号保护逗号）
DEFAULT_DOWNSCALE = (
    'scale=w="min(iw,1280)":h="min(ih,720)"'
    ':force_original_aspect_ratio=decrease:flags=bilinear')


class TestConstants(unittest.TestCase):

    def test_quality_constants_are_lowercase_keys(self):
        self.assertEqual(QUALITY_ORIGINAL, 'original')
        self.assertEqual(QUALITY_STANDARD, 'standard')
        self.assertEqual(QUALITY_SMOOTH, 'smooth')
        self.assertEqual(QUALITY_SMART, 'smart')

    def test_quality_values_cover_all_constants(self):
        self.assertEqual(
            QUALITY_VALUES,
            (QUALITY_ORIGINAL, QUALITY_STANDARD, QUALITY_SMOOTH, QUALITY_SMART))

    def test_default_quality_is_smart(self):
        self.assertEqual(DEFAULT_QUALITY, QUALITY_SMART)

    def test_labels_are_chinese_and_complete(self):
        self.assertEqual(QUALITY_LABELS[QUALITY_ORIGINAL], '原画')
        self.assertEqual(QUALITY_LABELS[QUALITY_STANDARD], '标准')
        self.assertEqual(QUALITY_LABELS[QUALITY_SMOOTH], '流畅')
        self.assertEqual(QUALITY_LABELS[QUALITY_SMART], '智能代理')
        self.assertEqual(tuple(QUALITY_LABELS), QUALITY_VALUES,
                         '标签顺序应与 QUALITY_VALUES 一致')
        for value in QUALITY_VALUES:
            self.assertIsInstance(QUALITY_LABELS[value], str)
            self.assertTrue(QUALITY_LABELS[value].strip())


class TestNormalizeQuality(unittest.TestCase):

    def test_valid_values_roundtrip(self):
        for value in QUALITY_VALUES:
            self.assertEqual(normalize_quality(value), value)

    def test_case_and_whitespace_are_ignored(self):
        self.assertEqual(normalize_quality(' SMOOTH '), QUALITY_SMOOTH)
        self.assertEqual(normalize_quality('Original'), QUALITY_ORIGINAL)
        self.assertEqual(normalize_quality('\tsmart\n'), QUALITY_SMART)

    def test_invalid_and_empty_fall_back_to_default(self):
        for value in (None, '', '   ', 'ultra', 'high', '原画', 0, 1.5,
                      [], {}, object()):
            self.assertEqual(normalize_quality(value), DEFAULT_QUALITY)

    def test_return_value_is_always_a_known_quality(self):
        for value in (None, 'nope', QUALITY_STANDARD):
            self.assertIn(normalize_quality(value), QUALITY_VALUES)


class TestSmartNeedsProxy(unittest.TestCase):

    def test_1080p_boundary_is_not_over_limit(self):
        self.assertFalse(smart_needs_proxy(1920, 1080))
        self.assertFalse(smart_needs_proxy(1920, 1080, 20_000_000))

    def test_width_or_height_over_limit(self):
        self.assertTrue(smart_needs_proxy(1921, 1080))
        self.assertTrue(smart_needs_proxy(1920, 1081))
        self.assertTrue(smart_needs_proxy(3840, 2160))
        self.assertTrue(smart_needs_proxy(1080, 1920), '竖屏 1080x1920 也需要代理')

    def test_small_videos_do_not_need_proxy(self):
        self.assertFalse(smart_needs_proxy(1280, 720))
        self.assertFalse(smart_needs_proxy(640, 360))
        self.assertFalse(smart_needs_proxy(1920, 800))

    def test_bitrate_above_20_mbps(self):
        self.assertFalse(smart_needs_proxy(1280, 720, 20_000_000))
        self.assertTrue(smart_needs_proxy(1280, 720, 20_000_001))
        self.assertTrue(smart_needs_proxy(1280, 720, '25000000'))

    def test_oversized_frames_need_proxy(self):
        # 1920x1080 是像素上限；任何一边超限都先被单边阈值捕获
        self.assertTrue(smart_needs_proxy(2000, 1040))
        self.assertTrue(smart_needs_proxy(2560, 1440))

    def test_tolerates_none_and_invalid_values(self):
        self.assertFalse(smart_needs_proxy(None, None))
        self.assertFalse(smart_needs_proxy('abc', 'xyz', 'bad'))
        self.assertFalse(smart_needs_proxy(-1, -1, -1))
        self.assertFalse(smart_needs_proxy(1280, 720, None))
        self.assertTrue(smart_needs_proxy('2560', '1440'))


class TestPreviewDownscaleFilter(unittest.TestCase):

    def test_default_filter_string_is_pinned(self):
        self.assertEqual(preview_downscale_filter(), DEFAULT_DOWNSCALE)
        self.assertIn('720', DEFAULT_DOWNSCALE)
        self.assertIn('min(ih,720)', DEFAULT_DOWNSCALE)

    def test_custom_canvas_limits(self):
        result = preview_downscale_filter(960, 540)
        self.assertIn('min(iw,960)', result)
        self.assertIn('min(ih,540)', result)
        self.assertIn('force_original_aspect_ratio=decrease', result)

    def test_expression_comma_is_double_quoted_for_mpv(self):
        # mpv 的 vf 列表用逗号分隔参数，min(iw,1280) 的逗号必须被双引号保护，
        # 否则 libmpv 0.42 会返回 MPV_ERROR_PROPERTY_FORMAT（-9）。
        result = preview_downscale_filter()
        self.assertIn('"min(iw,1280)"', result)
        self.assertIn('"min(ih,720)"', result)

    def test_does_not_upscale_small_video(self):
        # 只缩小不放大的语义由 min(iw,..) / min(ih,..) + decrease 保证，
        # 不能退化成固定 1280:720 的放大缩放。
        result = preview_downscale_filter()
        self.assertNotIn('scale=1280:720', result)
        self.assertIn('force_original_aspect_ratio=decrease', result)
        self.assertIn('flags=bilinear', result)

    def test_invalid_canvas_falls_back_to_default(self):
        for max_width, max_height in ((None, None), (0, 0), (-8, 'bad'),
                                      (1, 1)):
            self.assertEqual(preview_downscale_filter(max_width, max_height),
                             DEFAULT_DOWNSCALE)


class TestMpvRenderOptions(unittest.TestCase):

    def test_original_tier(self):
        options = mpv_render_options(QUALITY_ORIGINAL)
        self.assertEqual(options['scale'], 'lanczos')
        self.assertEqual(options['dscale'], 'mitchell')
        self.assertEqual(options['vd-lavc-fast'], 'no')
        self.assertEqual(options['framedrop'], 'no')
        self.assertEqual(options['vd-lavc-skiploopfilter'], 'none')

    def test_standard_tier(self):
        options = mpv_render_options(QUALITY_STANDARD)
        self.assertEqual(options['scale'], 'bicubic')
        self.assertEqual(options['dscale'], 'bilinear')
        self.assertEqual(options['framedrop'], 'decoder+vo')
        self.assertEqual(options['vd-lavc-fast'], 'no')

    def test_smooth_tier(self):
        options = mpv_render_options(QUALITY_SMOOTH)
        self.assertEqual(options['scale'], 'bilinear')
        self.assertEqual(options['dscale'], 'bilinear')
        self.assertEqual(options['vd-lavc-fast'], 'yes')
        self.assertEqual(options['vd-lavc-skiploopfilter'], 'all')
        self.assertEqual(options['framedrop'], 'decoder+vo')

    def test_smart_tier_uses_smooth_options(self):
        self.assertEqual(mpv_render_options(QUALITY_SMART),
                         mpv_render_options(QUALITY_SMOOTH))
        self.assertIsNot(mpv_render_options(QUALITY_SMART),
                         mpv_render_options(QUALITY_SMART),
                         '每次应返回独立拷贝')

    def test_invalid_quality_falls_back_to_smooth_options(self):
        self.assertEqual(mpv_render_options('ultra'),
                         mpv_render_options(QUALITY_SMOOTH))
        self.assertEqual(mpv_render_options(None),
                         mpv_render_options(QUALITY_SMOOTH))

    def test_all_values_are_strings_and_valid_mpv_values(self):
        allowed_properties = {
            'scale', 'dscale', 'vd-lavc-fast', 'vd-lavc-skiploopfilter',
            'framedrop', 'interpolation', 'deband', 'video-sync',
        }
        allowed_values = {
            'scale': {'lanczos', 'bicubic', 'bilinear'},
            'dscale': {'mitchell', 'bilinear'},
            'vd-lavc-fast': {'yes', 'no'},
            'vd-lavc-skiploopfilter': {'none', 'all'},
            'framedrop': {'no', 'decoder+vo'},
            'interpolation': {'yes', 'no'},
            'deband': {'yes', 'no'},
        }
        for quality in QUALITY_VALUES:
            options = mpv_render_options(quality)
            self.assertIsInstance(options, dict)
            self.assertTrue(options, '每个档位都要有渲染属性')
            for name, value in options.items():
                self.assertIn(name, allowed_properties, f'未验证的 mpv 属性: {name}')
                self.assertIsInstance(value, str)
                if name in allowed_values:
                    self.assertIn(value, allowed_values[name],
                                  f'{name} 的取值不是已实测的 mpv 合法值')

    def test_returned_dict_is_a_copy(self):
        options = mpv_render_options(QUALITY_ORIGINAL)
        options['scale'] = 'bilinear'
        self.assertEqual(mpv_render_options(QUALITY_ORIGINAL)['scale'],
                         'lanczos')


if __name__ == '__main__':
    unittest.main()
