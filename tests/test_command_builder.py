import unittest
from unittest.mock import MagicMock
from core.command_builder import CommandBuilder, can_copy_audio
from core.ffmpeg import GPUStatus, GPU_OK
from core.options import ConvertOptions


class TestCommandBuilder(unittest.TestCase):

    def setUp(self):
        self.mgr = MagicMock()
        self.builder = CommandBuilder(self.mgr)

    def test_build_filter_empty(self):
        opts = ConvertOptions()
        result = self.builder.build_filter(opts)
        self.assertEqual(result, [])

    def test_build_filter_width_only(self):
        opts = ConvertOptions(width=1920)
        result = self.builder.build_filter(opts)
        # 未指定的一边用 -2（就近取偶数），否则奇数高度会让 libx264 直接失败
        self.assertEqual(result, ['-vf', 'scale=1920:-2'])

    def test_build_filter_height_only(self):
        opts = ConvertOptions(height=1080)
        result = self.builder.build_filter(opts)
        self.assertEqual(result, ['-vf', 'scale=-2:1080'])

    def test_build_filter_both(self):
        opts = ConvertOptions(width=1920, height=1080)
        result = self.builder.build_filter(opts)
        self.assertEqual(result, ['-vf', 'scale=1920:1080'])

    def test_build_filter_fps(self):
        opts = ConvertOptions(fps=30)
        result = self.builder.build_filter(opts)
        self.assertEqual(result, ['-vf', 'fps=30'])

    def test_build_filter_combined(self):
        opts = ConvertOptions(width=1280, height=720, fps=60)
        result = self.builder.build_filter(opts)
        self.assertIn('scale=1280:720', result[1])
        self.assertIn('fps=60', result[1])

    def test_get_gpu_encoder_nvidia_mp4(self):
        self.mgr.gpu_type = 'nvidia'
        result = self.builder.get_gpu_encoder('.mp4')
        self.assertEqual(result, 'h264_nvenc')

    def test_get_gpu_encoder_nvidia_webm(self):
        self.mgr.gpu_type = 'nvidia'
        result = self.builder.get_gpu_encoder('.webm')
        self.assertIsNone(result)

    def test_get_gpu_encoder_amd(self):
        """AMD 走 h264_amf（原实现只在 converter 侧测过，抽取后钉在这里）"""
        self.mgr.gpu_type = 'amd'
        self.assertEqual(self.builder.get_gpu_encoder('.mov'), 'h264_amf')

    def test_get_gpu_encoder_intel(self):
        self.mgr.gpu_type = 'intel'
        self.assertEqual(self.builder.get_gpu_encoder('.mkv'), 'h264_qsv')

    def test_get_gpu_encoder_none(self):
        self.mgr.gpu_type = None
        result = self.builder.get_gpu_encoder('.mp4')
        self.assertIsNone(result)

    def test_get_gpu_quality_args_nvidia(self):
        self.mgr.gpu_type = 'nvidia'
        result = self.builder.get_gpu_quality_args(23)
        self.assertEqual(result, ['-cq', '23'])

    def test_get_gpu_quality_args_amd(self):
        self.mgr.gpu_type = 'amd'
        result = self.builder.get_gpu_quality_args(23)
        self.assertEqual(result, ['-qp_i', '23', '-qp_p', '23'])

    def test_get_gpu_quality_args_intel(self):
        self.mgr.gpu_type = 'intel'
        result = self.builder.get_gpu_quality_args(23)
        self.assertEqual(result, ['-global_quality', '23'])

    def test_get_gpu_quality_args_default(self):
        self.mgr.gpu_type = None
        result = self.builder.get_gpu_quality_args(23)
        self.assertEqual(result, ['-crf', '23'])

    def test_map_gpu_preset_nvidia(self):
        self.mgr.gpu_type = 'nvidia'
        self.assertEqual(self.builder.map_gpu_preset('ultrafast'), 'p1')
        self.assertEqual(self.builder.map_gpu_preset('medium'), 'p5')
        self.assertEqual(self.builder.map_gpu_preset('veryslow'), 'p7')

    def test_map_gpu_preset_amd(self):
        self.mgr.gpu_type = 'amd'
        self.assertEqual(self.builder.map_gpu_preset('medium'), 'balanced')

    def test_map_gpu_preset_intel(self):
        self.mgr.gpu_type = 'intel'
        self.assertEqual(self.builder.map_gpu_preset('medium'), 'medium')

    def test_build_video_opts_mp4_default(self):
        opts = ConvertOptions()
        result = self.builder.build_video_opts('.mp4', opts)
        self.assertIn('-c:v', result)
        self.assertIn('libx264', result)
        self.assertIn('-c:a', result)
        self.assertIn('aac', result)

    def test_build_video_opts_with_quality(self):
        opts = ConvertOptions(quality=20)
        result = self.builder.build_video_opts('.mp4', opts)
        self.assertIn('-crf', result)
        self.assertIn('20', result)

    def test_build_gif_opts_default(self):
        opts = ConvertOptions()
        result = self.builder.build_gif_opts(opts)
        self.assertIn('-vf', result)
        self.assertIn('palettegen', result[1])
        self.assertIn('paletteuse', result[1])
        self.assertIn('-loop', result)
        self.assertIn('-an', result)

    def test_build_gif_opts_custom(self):
        opts = ConvertOptions(width=320, fps=10, quality=8)
        result = self.builder.build_gif_opts(opts)
        self.assertIn('scale=320:-1', result[1])
        self.assertIn('fps=10', result[1])

    def test_build_audio_opts_mp3(self):
        result = self.builder.build_audio_opts('.mp3', ConvertOptions())
        self.assertIn('-c:a', result)
        self.assertIn('libmp3lame', result)

    def test_build_audio_opts_wav(self):
        result = self.builder.build_audio_opts('.wav', ConvertOptions())
        self.assertIn('pcm_s16le', result)

    def test_build_audio_opts_custom_bitrate(self):
        opts = ConvertOptions(audio_bitrate='320k')
        result = self.builder.build_audio_opts('.mp3', opts)
        self.assertIn('320k', result)

    def test_build_image_opts_jpg(self):
        opts = ConvertOptions(quality=85)
        result = self.builder.build_image_opts('.jpg', opts)
        self.assertIn('-q:v', result)
        self.assertNotIn('yuvj420p', result)

    def test_build_image_opts_png(self):
        opts = ConvertOptions(quality=85)
        result = self.builder.build_image_opts('.png', opts)
        self.assertIn('-compression_level', result)

    def test_build_image_opts_webp(self):
        opts = ConvertOptions(quality=85)
        result = self.builder.build_image_opts('.webp', opts)
        self.assertIn('-q:v', result)
        self.assertIn('85', result)

    def test_build_image_opts_applies_crop_before_scale(self):
        """图片裁剪 / 旋转走同一套 build_transform_filters，且排在 scale 之前。"""
        opts = ConvertOptions(crop_w=100, crop_h=80, crop_x=10, crop_y=20,
                              width=50, height=40)
        result = self.builder.build_image_opts('.jpg', opts)
        self.assertIn('-vf', result)
        vf = result[result.index('-vf') + 1]
        self.assertEqual(vf, 'crop=100:80:10:20,scale=50:40:flags=lanczos')

    def test_build_image_opts_applies_rotate_and_flip(self):
        opts = ConvertOptions(rotate=90, flip_h=True)
        result = self.builder.build_image_opts('.png', opts)
        self.assertIn('-vf', result)
        self.assertEqual(result[result.index('-vf') + 1], 'transpose=1,hflip')

    def test_build_image_opts_without_transform_has_no_vf(self):
        result = self.builder.build_image_opts('.jpg', ConvertOptions(quality=85))
        self.assertNotIn('-vf', result)

    def test_build_stream_copy_cmd(self):
        opts = ConvertOptions()
        result = self.builder.build_stream_copy_cmd(opts)
        self.assertIn('-c:v', result)
        self.assertIn('copy', result)
        self.assertIn('-c:a', result)

    def test_build_stream_copy_cmd_remove_audio(self):
        opts = ConvertOptions(remove_audio=True)
        result = self.builder.build_stream_copy_cmd(opts)
        self.assertIn('-c:v', result)
        self.assertIn('copy', result)
        self.assertIn('-an', result)

    def test_build_img_to_video_cmd(self):
        opts = ConvertOptions(quality=23, trim_duration='10')
        prefix = ['/fake/ffmpeg', '-y']
        result = self.builder.build_img_to_video_cmd('input.jpg', opts, prefix)
        self.assertIn('-loop', result)
        self.assertIn('-i', result)
        self.assertIn('input.jpg', result)
        self.assertIn('-t', result)
        self.assertIn('10', result)


class TestCommandBuilderPlatformGpu(unittest.TestCase):
    """macOS / Linux 硬件编码：用检测到的实际编码器，且不给 -preset"""

    def setUp(self):
        self.mgr = MagicMock()
        self.builder = CommandBuilder(self.mgr)

    def _use(self, hardware_type, encoder, hwaccel):
        """模拟 core.ffmpeg 检测成功的（真实 GPUStatus）状态"""
        self.mgr.gpu_type = hardware_type
        self.mgr.gpu_status = GPUStatus(
            hardware_type=hardware_type,
            hardware_name='Test GPU',
            encoder=encoder,
            hwaccel=hwaccel,
            usable=True,
            reason=GPU_OK,
        )

    def test_detected_encoder_wins_over_vendor_h264_map(self):
        """实际检测到的可能是 hevc_nvenc，不能永远返回 h264_nvenc"""
        self.mgr.gpu_type = 'nvidia'
        self.mgr.gpu_status = GPUStatus(
            hardware_type='nvidia', encoder='hevc_nvenc', hwaccel='cuda',
            usable=True, reason=GPU_OK)
        self.assertEqual(self.builder.get_gpu_encoder('.mp4'), 'hevc_nvenc')

    def test_macos_videotoolbox_encoder(self):
        self._use('apple', 'h264_videotoolbox', 'videotoolbox')
        self.assertEqual(self.builder.get_gpu_encoder('.mp4'), 'h264_videotoolbox')
        self.assertEqual(self.builder.get_gpu_encoder('.mov'), 'h264_videotoolbox')
        self.assertIsNone(self.builder.get_gpu_encoder('.webm'))
        self.assertEqual(self.builder.get_gpu_quality_args(20), ['-q:v', '61'])

    def test_linux_vaapi_encoder(self):
        self._use('vaapi', 'h264_vaapi', 'vaapi')
        self.assertEqual(self.builder.get_gpu_encoder('.mkv'), 'h264_vaapi')
        self.assertEqual(self.builder.get_gpu_quality_args(23), ['-qp', '23'])

    def test_videotoolbox_and_vaapi_have_no_preset(self):
        for hardware_type, encoder, hwaccel in (
                ('apple', 'h264_videotoolbox', 'videotoolbox'),
                ('vaapi', 'h264_vaapi', 'vaapi')):
            with self.subTest(hardware_type=hardware_type):
                self._use(hardware_type, encoder, hwaccel)
                self.assertIsNone(self.builder.map_gpu_preset('medium'))
                opts = ConvertOptions(quality=20, preset='medium', use_gpu=True)
                args = self.builder.build_video_opts('.mp4', opts)
                self.assertIn(encoder, args)
                self.assertNotIn('-preset', args)

    def test_videotoolbox_img_to_video_has_no_preset(self):
        self._use('apple', 'h264_videotoolbox', 'videotoolbox')
        opts = ConvertOptions(quality=20, preset='medium', use_gpu=True,
                              trim_duration='5')
        cmd = self.builder.build_img_to_video_cmd('in.jpg', opts, ['/fake/ffmpeg', '-y'])
        self.assertIn('h264_videotoolbox', cmd)
        self.assertNotIn('-preset', cmd)
        self.assertIn('-q:v', cmd)

    def test_windows_nvenc_preset_unchanged(self):
        self._use('nvidia', 'h264_nvenc', 'cuda')
        self.assertEqual(self.builder.map_gpu_preset('medium'), 'p5')
        opts = ConvertOptions(quality=20, preset='medium', use_gpu=True)
        args = self.builder.build_video_opts('.mp4', opts)
        self.assertEqual(args[args.index('-preset') + 1], 'p5')
        self.assertIn('-cq', args)

    def test_windows_amd_intel_preset_unchanged(self):
        self._use('amd', 'h264_amf', 'd3d11va')
        self.assertEqual(self.builder.map_gpu_preset('medium'), 'balanced')
        self._use('intel', 'h264_qsv', 'qsv')
        self.assertEqual(self.builder.map_gpu_preset('medium'), 'medium')

    def test_unusable_status_falls_back_to_vendor_map(self):
        """检测结论不可用时不能凭空返回编码器"""
        self.mgr.gpu_type = None
        self.mgr.gpu_status = GPUStatus(reason='no_hardware')
        self.assertIsNone(self.builder.get_gpu_encoder('.mp4'))
        self.assertEqual(self.builder.get_gpu_quality_args(20), ['-crf', '20'])

    def test_legacy_gpu_type_only_still_works(self):
        """只设了 gpu_type 的旧调用方（MagicMock）继续走厂商映射"""
        self.mgr.gpu_type = 'nvidia'
        self.assertEqual(self.builder.get_gpu_encoder('.mp4'), 'h264_nvenc')
        self.assertIsNone(self.builder.get_gpu_encoder('.webm'))

    def test_vaapi_appends_hwupload_filter(self):
        """VAAPI 编码器只吃显存帧，滤镜链末尾必须 format=nv12,hwupload"""
        self._use('vaapi', 'h264_vaapi', 'vaapi')
        opts = ConvertOptions(quality=23, use_gpu=True, width=1280, height=720)
        args = self.builder.build_video_opts('.mp4', opts)
        vf = args[args.index('-vf') + 1]
        self.assertIn('scale=1280:720', vf)
        self.assertTrue(vf.endswith('format=nv12,hwupload'))

    def test_vaapi_uploads_even_without_other_filters(self):
        self._use('vaapi', 'h264_vaapi', 'vaapi')
        args = self.builder.build_video_opts('.mp4', ConvertOptions(quality=23, use_gpu=True))
        self.assertEqual(args[args.index('-vf') + 1], 'format=nv12,hwupload')

    def test_nvenc_and_videotoolbox_have_no_upload_filter(self):
        for hardware_type, encoder, hwaccel in (
                ('nvidia', 'h264_nvenc', 'cuda'),
                ('apple', 'h264_videotoolbox', 'videotoolbox')):
            with self.subTest(hardware_type=hardware_type):
                self._use(hardware_type, encoder, hwaccel)
                args = self.builder.build_video_opts(
                    '.mp4', ConvertOptions(quality=20, use_gpu=True, width=640))
                self.assertNotIn('hwupload', ' '.join(args))

    def test_vaapi_img_to_video_drops_pix_fmt(self):
        """VAAPI 图片转视频不能固定 -pix_fmt yuv420p（要上传显存）"""
        self._use('vaapi', 'h264_vaapi', 'vaapi')
        opts = ConvertOptions(quality=23, use_gpu=True, trim_duration='5')
        cmd = self.builder.build_img_to_video_cmd('in.png', opts, ['/fake/ffmpeg', '-y'])
        self.assertNotIn('-pix_fmt', cmd)
        self.assertIn('format=nv12,hwupload', ' '.join(cmd))

    def test_img_to_video_windows_keeps_pix_fmt(self):
        """Windows NVENC 图片转视频参数保持原样（含 -pix_fmt yuv420p）"""
        self._use('nvidia', 'h264_nvenc', 'cuda')
        opts = ConvertOptions(quality=20, use_gpu=True, trim_duration='5')
        cmd = self.builder.build_img_to_video_cmd('in.png', opts, ['/fake/ffmpeg', '-y'])
        self.assertEqual(cmd[cmd.index('-pix_fmt') + 1], 'yuv420p')


class TestGpuRateControlAndLookahead(unittest.TestCase):
    """GPU 码率控制模式 / lookahead 与软件 x264/x265 lookahead。"""

    def setUp(self):
        self.mgr = MagicMock()
        self.builder = CommandBuilder(self.mgr)

    def _use(self, hardware_type, encoder, hwaccel):
        self.mgr.gpu_type = hardware_type
        self.mgr.gpu_status = GPUStatus(
            hardware_type=hardware_type,
            hardware_name='Test GPU',
            encoder=encoder,
            hwaccel=hwaccel,
            usable=True,
            reason=GPU_OK,
        )

    def test_nvenc_vbr_and_lookahead(self):
        self._use('nvidia', 'h264_nvenc', 'cuda')
        opts = ConvertOptions(quality=20, use_gpu=True,
                              rate_control='vbr', lookahead=32)
        args = self.builder.build_video_opts('.mp4', opts)
        self.assertEqual(args[args.index('-rc') + 1], 'vbr')
        self.assertEqual(args[args.index('-rc-lookahead') + 1], '32')

    def test_nvenc_cqp_uses_qp(self):
        self._use('nvidia', 'hevc_nvenc', 'cuda')
        opts = ConvertOptions(quality=20, use_gpu=True, rate_control='cqp')
        args = self.builder.build_video_opts('.mp4', opts)
        self.assertEqual(args[args.index('-rc') + 1], 'constqp')
        self.assertIn('-qp', args)
        self.assertNotIn('-cq', args)

    def test_vaapi_rc_mode(self):
        self._use('vaapi', 'h264_vaapi', 'vaapi')
        opts = ConvertOptions(quality=23, use_gpu=True, rate_control='cbr',
                              bitrate='2M')
        args = self.builder.build_video_opts('.mkv', opts)
        self.assertEqual(args[args.index('-rc_mode') + 1], 'CBR')
        self.assertEqual(args[args.index('-b:v') + 1], '2M')

    def test_amd_cq_uses_qvbr_quality_level(self):
        self._use('amd', 'h264_amf', 'd3d11va')
        opts = ConvertOptions(quality=20, use_gpu=True, rate_control='cq')
        args = self.builder.build_video_opts('.mp4', opts)
        self.assertEqual(args[args.index('-rc') + 1], 'qvbr')
        self.assertEqual(args[args.index('-qvbr_quality_level') + 1], '20')

    def test_software_lookahead_only_for_x26x(self):
        opts = ConvertOptions(codec='libx265', lookahead=16)
        args = self.builder.build_video_opts('.mp4', opts)
        self.assertEqual(args[args.index('-rc-lookahead') + 1], '16')
        opts = ConvertOptions(codec='libvpx-vp9', use_gpu=False, lookahead=16)
        args = self.builder.build_video_opts('.webm', opts)
        self.assertNotIn('-rc-lookahead', args)


class TestAudioCopy(unittest.TestCase):
    """只改视频时音频直接流复制（``-c:a copy``）的兼容性判定。"""

    def setUp(self):
        self.mgr = MagicMock()
        self.builder = CommandBuilder(self.mgr)

    def test_can_copy_audio_compatibility(self):
        self.assertTrue(can_copy_audio('aac', '.mp4'))
        self.assertTrue(can_copy_audio('opus', '.mkv'))
        self.assertTrue(can_copy_audio('opus', '.webm'))
        self.assertFalse(can_copy_audio('opus', '.mp4'))
        self.assertFalse(can_copy_audio('aac', '.webm'))
        self.assertFalse(can_copy_audio('', '.mp4'))
        self.assertFalse(can_copy_audio('aac', '.unknown'))

    def test_build_video_opts_copies_compatible_audio(self):
        opts = ConvertOptions(quality=23)
        result = self.builder.build_video_opts(
            '.mp4', opts, source_audio_codec='aac')
        self.assertEqual(result[result.index('-c:a') + 1], 'copy')
        self.assertNotIn('-b:a', result)

    def test_build_video_opts_reencodes_incompatible_audio(self):
        opts = ConvertOptions(quality=23)
        result = self.builder.build_video_opts(
            '.mp4', opts, source_audio_codec='opus')
        self.assertEqual(result[result.index('-c:a') + 1], 'aac')
        self.assertIn('-b:a', result)

    def test_explicit_audio_options_disable_copy(self):
        opts = ConvertOptions(audio_codec='aac', audio_bitrate='128k')
        result = self.builder.build_video_opts(
            '.mp4', opts, source_audio_codec='aac')
        self.assertEqual(result[result.index('-c:a') + 1], 'aac')
        self.assertEqual(result[result.index('-b:a') + 1], '128k')

    def test_lossless_audio_has_no_bitrate(self):
        result = self.builder.build_audio_opts('.flac', ConvertOptions())
        self.assertEqual(result, ['-c:a', 'flac'])
        result = self.builder.build_audio_opts('.wav', ConvertOptions())
        self.assertEqual(result, ['-c:a', 'pcm_s16le'])

    def test_explicit_copy_audio_codec_has_no_bitrate(self):
        opts = ConvertOptions(audio_codec='copy')
        result = self.builder.build_audio_opts('.mp4', opts)
        self.assertEqual(result, ['-c:a', 'copy'])


if __name__ == '__main__':
    unittest.main()
