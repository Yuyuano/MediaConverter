"""审查报告 editor 域回归（滤镜转义 / 水印限长 / 导出保护 / 预览安全 / 模型与选项）。

对应审查报告：
* P1 额外发现 3 条：文字水印 ``%`` / 单引号、字幕路径单引号（export_plan）
* P1 core：#1 水印无限导出、#3b 多段导出 output==input、#12/#14 预览加载与并发、
  #13 EditModel 清洗、#14 ConvertOptions 校验被绕过
* P2 FFmpeg：#12 滤镜偶数/上界、#13 map_gpu_preset 按编码器家族、
  #14 use_gpu=False 显式硬件编码器
* P2 core：#1 选项 NaN/inf、#2 EditModel、#3 parse_timecode、#8 雪碧图子进程/回调、
  #11 临时文件清理与启动清理、#12 loudnorm 信任边界、#13 序列导出限制、
  #14 预览线程安全
"""
import builtins
import ctypes.util
import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).parent))

from core import platform_compat as pc  # noqa: E402
from core import preview_pipeline as preview_module  # noqa: E402
from core.analysis import MAX_LOUDNORM_LOG_CHARS, parse_loudnorm  # noqa: E402
from core.command_builder import (  # noqa: E402
    MAX_FILTER_DIM, CommandBuilder, build_filter_chain,
    build_transform_filters,
)
from core.edit import EditModel, parse_timecode  # noqa: E402
from core.export_plan import (  # noqa: E402
    STALE_TMP_HOURS, _escape_drawtext, _escape_filter_path, _find_font_file,
    build_export_plan, cleanup_plan, cleanup_stale,
)
from core.options import ConvertOptions  # noqa: E402
from core.options_builder import merge_options  # noqa: E402
from core.preview_pipeline import (  # noqa: E402
    PreviewPipeline, PreviewUnavailable,
)
from core.sequence import SequenceClip  # noqa: E402
from core.sequence_export import build_sequence_plan  # noqa: E402
from core.sprites import (  # noqa: E402
    STALE_SPRITE_HOURS, SpriteGenerator, cleanup_sprites,
)
from core.sprites import cleanup_stale as cleanup_stale_sprites  # noqa: E402
from core.target_size import MIN_VIDEO_KBPS, target_size_to_bitrate  # noqa: E402
from isolation import temp_data_root  # noqa: E402

FFMPEG = ROOT / 'ffmpeg' / pc.FFMPEG_EXE


class _Mgr:
    gpu_type = None
    gpu_status = None


class _StubConverter:
    ffmpeg_path = '/fake/ffmpeg'
    gpu_type = ''

    def __init__(self, ffmpeg_path=None):
        if ffmpeg_path is not None:
            self.ffmpeg_path = str(ffmpeg_path)
        self.command_builder = CommandBuilder(_Mgr())

    def build_command(self, input_file, output_file, opts):
        return ['simple', input_file, output_file]


def _value_after(cmd, flag):
    try:
        return cmd[cmd.index(flag) + 1]
    except (ValueError, IndexError):
        return ''


def _try_symlink(link: Path, target: Path) -> bool:
    try:
        os.symlink(target, link, target_is_directory=target.is_dir())
        return True
    except (AttributeError, NotImplementedError, OSError):
        return False


def _md5(path: Path) -> str:
    return hashlib.md5(path.read_bytes()).hexdigest()


# ══════════════════════════════════════════════════════════════════════
# 滤镜转义（P1 额外 3 条）
# ══════════════════════════════════════════════════════════════════════

class TestFilterEscapingUnit(unittest.TestCase):
    """转义结果与命令形状（不执行 FFmpeg）。"""

    def test_drawtext_percent_is_left_literal(self):
        # expansion=none 让 % / %{n} 按字面渲染，不能再转义成 \%
        self.assertEqual(_escape_drawtext('50% 完成'), '50% 完成')
        self.assertEqual(_escape_drawtext('%{n}'), '%{n}')
        self.assertEqual(_escape_drawtext('100%%'), '100%%')

    def test_filter_path_escapes_two_levels_without_quotes(self):
        escaped = _escape_filter_path("D:/it's;a,b[c].srt")
        self.assertNotIn("'", escaped.replace("\\'", ''), '不能留下未转义单引号')
        self.assertIn('\\:', escaped)          # 参数级冒号
        self.assertIn('\\;', escaped)
        self.assertIn('\\,', escaped)
        self.assertIn('\\[', escaped)
        self.assertIn('\\]', escaped)
        self.assertIn("\\\\\\'", escaped)      # 两级转义后的单引号
        self.assertNotIn('filename=', escaped)

    def test_drawtext_command_uses_expansion_none_and_bare_text(self):
        plan = build_export_plan(
            _StubConverter(), 'C:/tmp/in.mp4', 'C:/tmp/out.mp4',
            EditModel(watermark_text="50% 完成 it's: a,b;c[d]"),
            source_duration=30.0)
        self.assertIsNotNone(plan)
        vf = _value_after(plan.cmd, '-vf')
        self.assertIn('drawtext=', vf)
        self.assertIn('expansion=none', vf)
        self.assertIn('text=50% 完成', vf)
        self.assertNotIn("text='", vf, '文本不能用单引号包裹（单引号会被吞）')

    def test_subtitle_command_uses_bare_filename(self):
        plan = build_export_plan(
            _StubConverter(), 'C:/tmp/in.mp4', 'C:/tmp/out.mp4',
            EditModel(subtitle_file="C:/tmp/it's; a,b[c].srt"),
            source_duration=30.0)
        self.assertIsNotNone(plan)
        vf = _value_after(plan.cmd, '-vf')
        self.assertIn('subtitles=filename=', vf)
        self.assertNotIn("filename='", vf, '路径不能用单引号包裹')
        self.assertIn("it\\\\\\'s", vf, '单引号必须两级转义并保留在路径里')


@unittest.skipUnless(FFMPEG.is_file(), '需要项目自带 ffmpeg 才能做实拍渲染校验')
class TestFilterEscapingRealFFmpeg(unittest.TestCase):
    """用真实 FFmpeg 渲染，与 textfile 基准逐像素（md5）比对。"""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix='mediaconverter-editor-ff-')
        cls.dir = Path(cls.tmp.name)
        cls.video = cls.dir / 'in.mp4'
        result = subprocess.run(
            [str(FFMPEG), '-hide_banner', '-loglevel', 'error', '-y',
             '-f', 'lavfi', '-i', 'color=c=black:s=320x140:d=0.3:r=10',
             '-c:v', 'libx264', '-preset', 'ultrafast', '-pix_fmt', 'yuv420p',
             str(cls.video)],
            capture_output=True, text=True, encoding='utf-8', errors='replace')
        if result.returncode != 0 or not cls.video.is_file():
            cls.tmp.cleanup()
            raise unittest.SkipTest('无法用自带 FFmpeg 生成测试视频')
        listing = subprocess.run(
            [str(FFMPEG), '-hide_banner', '-filters'],
            capture_output=True, text=True, encoding='utf-8', errors='replace')
        cls.filters = listing.stdout if listing.returncode == 0 else ''

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def _require_filter(self, name):
        if name not in self.filters:
            self.skipTest(f'自带 FFmpeg 未编译 {name} 滤镜')

    def _render(self, vf, name):
        out = self.dir / f'{name}.png'
        result = subprocess.run(
            [str(FFMPEG), '-hide_banner', '-loglevel', 'error', '-y',
             '-i', str(self.video), '-vf', vf, '-frames:v', '1', str(out)],
            capture_output=True, text=True, encoding='utf-8', errors='replace')
        self.assertEqual(result.returncode, 0,
                         f'FFmpeg 渲染失败: {result.stderr[-400:]}')
        return _md5(out)

    def _text_plan_vf(self, text):
        plan = build_export_plan(
            _StubConverter(FFMPEG), str(self.video),
            str(self.dir / 'out.mp4'), EditModel(watermark_text=text),
            source_duration=0.3)
        self.assertIsNotNone(plan)
        vf = _value_after(plan.cmd, '-vf')
        self.assertIn('drawtext=', vf)
        return vf

    def test_text_watermark_matches_textfile_ground_truth(self):
        """含 % / 单引号 / 冒号 / 逗号 / 分号 / 方括号 / 反斜杠的文本逐像素一致。"""
        self._require_filter('drawtext')
        if not _find_font_file():
            self.skipTest('当前环境没有可用于 drawtext 的字体')
        texts = [
            '50% 完成',
            '100% off',
            "it's",
            '%{n}',
            'foo=bar',
            'a:b,c;d[e]',
            'C:\\dir [x] ; , %',
            "it's 50% 完成: a,b;c[d]\\e",
        ]
        marker = ':expansion=none:text='
        for index, text in enumerate(texts):
            with self.subTest(text=text):
                vf = self._text_plan_vf(text)
                start = vf.index(marker)
                prefix = vf[:start + len(':expansion=none:')]
                rest = vf[start + len(marker):]
                split_at = rest.index(':fontcolor=')
                suffix = rest[split_at:]
                textfile = self.dir / f'truth_{index}.txt'
                textfile.write_text(text, encoding='utf-8')
                truth_vf = (prefix
                            + f'textfile={_escape_filter_path(str(textfile))}'
                            + suffix)
                rendered = self._render(vf, f'plan_{index}')
                expected = self._render(truth_vf, f'truth_{index}')
                self.assertEqual(rendered, expected,
                                 f'渲染结果与 textfile 基准不一致: {text!r}')

    def test_subtitle_path_with_quotes_semicolons_brackets(self):
        self._require_filter('subtitles')
        nasty_dir = self.dir / "字幕 it's;a,b[c] dir"
        nasty_dir.mkdir(exist_ok=True)
        nasty_srt = nasty_dir / "it's;a,b[c].srt"
        content = "1\n00:00:00,000 --> 00:00:05,000\nIt's 50% done: a,b;c[d]\n\n"
        nasty_srt.write_text(content, encoding='utf-8')
        safe_srt = self.dir / 'safe.srt'
        safe_srt.write_text(content, encoding='utf-8')

        plan = build_export_plan(
            _StubConverter(FFMPEG), str(self.video),
            str(self.dir / 'sub_out.mp4'),
            EditModel(subtitle_file=str(nasty_srt)), source_duration=0.3)
        self.assertIsNotNone(plan)
        vf = _value_after(plan.cmd, '-vf')
        self.assertIn('subtitles=filename=', vf)
        rendered = self._render(vf, 'sub_nasty')
        truth_vf = f'subtitles=filename={_escape_filter_path(str(safe_srt))}'
        expected = self._render(truth_vf, 'sub_safe')
        self.assertEqual(rendered, expected)

    def test_watermark_image_path_with_quotes_runs(self):
        self._require_filter('overlay')
        nasty_dir = self.dir / "水印 it's;a,b[c] dir"
        nasty_dir.mkdir(exist_ok=True)
        logo_safe = self.dir / 'logo.png'
        subprocess.run(
            [str(FFMPEG), '-hide_banner', '-loglevel', 'error', '-y',
             '-f', 'lavfi', '-i', 'color=c=red:s=40x40', '-frames:v', '1',
             str(logo_safe)], check=True, capture_output=True)
        logo_nasty = nasty_dir / "it's;a,b[c] logo.png"
        shutil.copyfile(logo_safe, logo_nasty)

        outputs = []
        for tag, logo in (('safe', logo_safe), ('nasty', logo_nasty)):
            out = self.dir / f'wm_{tag}.mp4'
            plan = build_export_plan(
                _StubConverter(FFMPEG), str(self.video), str(out),
                EditModel(watermark_image=str(logo), watermark_size=40),
                source_duration=0.3)
            self.assertIsNotNone(plan)
            result = subprocess.run(plan.cmd, capture_output=True, text=True,
                                    encoding='utf-8', errors='replace', timeout=30)
            self.assertEqual(result.returncode, 0,
                             f'水印导出失败: {result.stderr[-400:]}')
            frame = self.dir / f'wm_{tag}.png'
            subprocess.run(
                [str(FFMPEG), '-hide_banner', '-loglevel', 'error', '-y',
                 '-i', str(out), '-frames:v', '1', str(frame)],
                check=True, capture_output=True)
            outputs.append(_md5(frame))
        self.assertEqual(outputs[0], outputs[1])

    def test_video_watermark_with_unknown_duration_terminates(self):
        """源时长未知 + 选区到片尾：循环视频水印必须有限结束（旧实现永不结束）。"""
        self._require_filter('overlay')
        out = self.dir / 'wm_loop.mp4'
        plan = build_export_plan(
            _StubConverter(FFMPEG), str(self.video), str(out),
            EditModel(watermark_video=str(self.video), watermark_size=80),
            source_duration=0.0)
        self.assertIsNotNone(plan)
        graph = _value_after(plan.cmd, '-filter_complex')
        self.assertIn('shortest=1', graph)
        self.assertIn('-shortest', plan.cmd)
        result = subprocess.run(plan.cmd, capture_output=True, text=True,
                                encoding='utf-8', errors='replace', timeout=20)
        self.assertEqual(result.returncode, 0,
                         f'循环水印导出失败: {result.stderr[-400:]}')
        self.assertTrue(out.is_file() and out.stat().st_size > 0)


# ══════════════════════════════════════════════════════════════════════
# P1 core #1：水印无限导出
# ══════════════════════════════════════════════════════════════════════

class TestWatermarkTermination(unittest.TestCase):

    def _plan(self, model, source_duration=30.0):
        plan = build_export_plan(
            _StubConverter(), 'C:/tmp/in.mp4', 'C:/tmp/out.mp4', model,
            source_duration=source_duration)
        self.assertIsNotNone(plan)
        return plan

    def test_unknown_duration_whole_selection_has_finite_end(self):
        plan = self._plan(EditModel(watermark_video='C:/tmp/wm.mp4'),
                          source_duration=0.0)
        graph = _value_after(plan.cmd, '-filter_complex')
        self.assertIn('shortest=1', graph, 'overlay 必须 shortest=1')
        self.assertIn('-shortest', plan.cmd, '输出侧必须有有限结束条件')
        self.assertEqual(_value_after(plan.cmd, '-t'), '', '未知时长不能伪造 -t')
        self.assertEqual(plan.cmd[-1], 'C:/tmp/out.mp4',
                         '输出路径必须是最后一个参数（converter.run_command 契约）')

    def test_known_duration_whole_selection_gets_output_cap(self):
        plan = self._plan(EditModel(watermark_video='C:/tmp/wm.mp4'),
                          source_duration=30.0)
        cmd = plan.cmd
        self.assertIn('shortest=1', _value_after(cmd, '-filter_complex'))
        self.assertEqual(cmd.count('-t'), 1)
        self.assertEqual(_value_after(cmd, '-t'), '00:00:30.000')
        self.assertNotIn('-shortest', cmd)
        self.assertEqual(cmd[-1], 'C:/tmp/out.mp4')

    def test_selection_and_speed_convert_output_cap(self):
        plan = self._plan(
            EditModel(start=10, end=20, speed=2.0,
                      watermark_video='C:/tmp/wm.mp4'),
            source_duration=30.0)
        cmd = plan.cmd
        self.assertEqual(cmd.count('-t'), 2, '输入侧 -t + 输出侧封顶')
        self.assertEqual(_value_after(cmd, '-t'), '00:00:10.000')
        # 输出侧 -t 必须是变速后的时长（10s / 2 = 5s）
        output_t = [cmd[i + 1] for i, token in enumerate(cmd) if token == '-t']
        self.assertEqual(output_t[-1], '00:00:05.000')

    def test_unknown_duration_with_selection_uses_t(self):
        plan = self._plan(
            EditModel(start=0, end=4, watermark_video='C:/tmp/wm.mp4'),
            source_duration=0.0)
        self.assertEqual(_value_after(plan.cmd, '-t'), '00:00:04.000')
        self.assertNotIn('-shortest', plan.cmd)

    def test_image_watermark_not_forced_shortest(self):
        plan = self._plan(EditModel(watermark_image='C:/tmp/wm.png'))
        graph = _value_after(plan.cmd, '-filter_complex')
        self.assertNotIn('shortest=1', graph)
        self.assertNotIn('-shortest', plan.cmd)

    def test_normal_export_unaffected(self):
        plan = self._plan(EditModel(start=1, end=5))
        self.assertEqual(plan.cmd[0], 'simple')
        self.assertNotIn('-shortest', plan.cmd)


# ══════════════════════════════════════════════════════════════════════
# P1 core #3b：导出 output == input 保护
# ══════════════════════════════════════════════════════════════════════

class TestExportSameFileProtection(unittest.TestCase):

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix='mediaconverter-same-')
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)
        self.source = self.dir / 'in.mp4'
        self.source.write_bytes(b'x')

    def test_advanced_export_rejects_output_equal_to_input(self):
        plan = build_export_plan(
            _StubConverter(), str(self.source), str(self.source),
            EditModel(watermark_text='x'), source_duration=10.0)
        self.assertIsNone(plan)

    def test_simple_export_rejects_output_equal_to_input(self):
        plan = build_export_plan(
            _StubConverter(), str(self.source), str(self.source),
            EditModel(start=1, end=5), source_duration=10.0)
        self.assertIsNone(plan)

    def test_hardlink_output_rejected(self):
        link = self.dir / 'link.mp4'
        try:
            os.link(self.source, link)
        except (OSError, NotImplementedError, AttributeError):
            self.skipTest('当前文件系统不支持硬链接')
        plan = build_export_plan(
            _StubConverter(), str(self.source), str(link),
            EditModel(watermark_text='x'), source_duration=10.0)
        self.assertIsNone(plan)

    def test_symlink_output_rejected(self):
        link = self.dir / 'symlink.mp4'
        if not _try_symlink(link, self.source):
            self.skipTest('当前环境无法创建符号链接')
        plan = build_export_plan(
            _StubConverter(), str(self.source), str(link),
            EditModel(watermark_text='x'), source_duration=10.0)
        self.assertIsNone(plan)

    def test_case_variant_rejected_on_windows(self):
        if not pc.IS_WINDOWS:
            self.skipTest('大小写不敏感仅 Windows')
        variant = self.dir / 'IN.MP4'
        plan = build_export_plan(
            _StubConverter(), str(self.source), str(variant),
            EditModel(watermark_text='x'), source_duration=10.0)
        self.assertIsNone(plan)

    def test_different_output_accepted(self):
        out = self.dir / 'out.mp4'
        plan = build_export_plan(
            _StubConverter(), str(self.source), str(out),
            EditModel(watermark_text='x'), source_duration=10.0)
        self.assertIsNotNone(plan)

    def test_sequence_export_same_file_and_missing_source(self):
        out = self.dir / 'out.mp4'
        clip = SequenceClip(source=str(self.source), duration=10.0,
                            width=1280, height=720, fps=30.0, has_audio=True)
        model = EditModel(width=1280, height=720, fps=30.0)
        self.assertIsNone(build_sequence_plan(
            _StubConverter(), [clip], str(self.source), model))
        self.assertIsNotNone(build_sequence_plan(
            _StubConverter(), [clip], str(out), model))
        missing = SequenceClip(source=str(self.dir / 'missing.mp4'),
                               duration=10.0, width=1280, height=720,
                               fps=30.0, has_audio=True)
        self.assertIsNone(build_sequence_plan(
            _StubConverter(), [missing], str(out), model))


# ══════════════════════════════════════════════════════════════════════
# P1 core #13 / P2 core #2/#3：EditModel 清洗与 parse_timecode
# ══════════════════════════════════════════════════════════════════════

class TestEditModelRobustness(unittest.TestCase):

    def test_construction_with_garbage_does_not_raise(self):
        model = EditModel(
            start='abc', end='def', crop_x='x', crop_y=None, crop_w=float('nan'),
            crop_h='y', rotate='q', width='big', height=float('inf'),
            fps='fast', speed='fast', denoise=7, audio_track='a',
            subtitle_track=float('inf'), segment_seconds='q',
            subtitle_file=123, watermark_text=None, watermark_position=None,
            metadata_title=456, watermark_size='huge')
        self.assertIsInstance(model.normalized(), EditModel)
        self.assertIsInstance(model.validate(), list)
        self.assertIsInstance(model.to_options('mp4', 30.0), ConvertOptions)
        self.assertIsInstance(model.to_mpv_vf(), str)
        self.assertIsInstance(model.has_advanced_effects(), bool)

    def test_valid_semantics_preserved(self):
        model = EditModel(start=1, end=2, crop_x=10, crop_y=20,
                          crop_w=800, crop_h=600, rotate=270, flip_h=True,
                          flip_v=True, width=1280, height=720, fps=29.97)
        self.assertEqual(model.validate(30.0), [])
        self.assertEqual(model.crop(), (800, 600, 10, 20))
        opts = model.to_options('mp4', 30.0)
        self.assertEqual((opts.crop_w, opts.crop_h, opts.rotate),
                         (800, 600, 270))
        self.assertAlmostEqual(opts.fps, 29.97)

    def test_validate_reports_without_raising_after_post_assignment(self):
        model = EditModel()
        model.start = 'abc'
        model.end = float('nan')
        model.width = 'wide'
        model.height = 1
        model.fps = float('inf')
        model.rotate = 'spin'
        model.crop_w = 'c'
        model.crop_h = 3
        model.speed = 'fast'
        model.segment_seconds = 'x'
        model.audio_track = float('inf')
        problems = model.validate(30.0)
        self.assertTrue(problems)
        self.assertTrue(any('入点' in item for item in problems))
        self.assertTrue(any('出点' in item for item in problems))
        self.assertTrue(any('宽度' in item for item in problems))
        self.assertTrue(any('高度' in item for item in problems))
        self.assertTrue(any('帧率' in item for item in problems))
        self.assertTrue(any('旋转' in item for item in problems))
        self.assertTrue(any('速度' in item for item in problems))
        fixed = model.normalized(30.0)
        self.assertIsInstance(fixed, EditModel)
        self.assertIsNone(fixed.crop_w)
        self.assertIsNone(fixed.width)

    def test_converged_invalid_constructor_values_are_still_reported(self):
        """__post_init__ 清洗后，validate() 仍对原始非法输入给出问题而不是静默放过。"""
        cases = [
            (EditModel(start='abc'), '入点'),
            (EditModel(end='abc'), '出点'),
            (EditModel(start=-5), '入点不能是负数'),
            (EditModel(end=-1), '出点不能是负数'),
            (EditModel(rotate='spin'), '旋转'),
            (EditModel(segment_seconds='x'), '分段'),
        ]
        for model, expected in cases:
            with self.subTest(expected=expected):
                problems = model.validate(30.0)
                self.assertTrue(any(expected in item for item in problems),
                                f'{expected!r} not in {problems!r}')
        # 后续把字段改回合法值后，对应的构造期问题自动失效
        fixed = EditModel(start='abc', rotate='spin')
        fixed.start = 5
        fixed.rotate = 90
        self.assertEqual(fixed.validate(30.0), [])

    def test_normalized_clamps_invalid_rotate_and_crops(self):
        model = EditModel(crop_w=100, crop_h=None, crop_x=5, crop_y=6,
                          rotate=45, width=0, height=-2, fps=0)
        fixed = model.normalized()
        self.assertIsNone(fixed.crop_w)
        self.assertIsNone(fixed.crop_h)
        self.assertEqual((fixed.rotate, fixed.width, fixed.height, fixed.fps),
                         (0, None, None, None))

    def test_sequence_plan_with_hostile_model_returns_plan_or_none(self):
        tmp = tempfile.TemporaryDirectory(prefix='mediaconverter-hostile-')
        self.addCleanup(tmp.cleanup)
        source = Path(tmp.name) / 'a.mp4'
        source.write_bytes(b'x')
        clip = SequenceClip(source=str(source), duration=10.0,
                            width=1280, height=720, fps=30.0, has_audio=True)
        model = EditModel()
        model.width = 'abc'
        model.height = 'def'
        model.fps = 'fast'
        model.speed = 'fast'
        model.crop_w = 'x'
        model.crop_h = 'y'
        plan = build_sequence_plan(
            _StubConverter(), [clip], str(Path(tmp.name) / 'out.mp4'), model)
        self.assertIsNotNone(plan)
        self.assertIn('scale=1280:720', _value_after(plan.cmd, '-filter_complex'))

    def test_validate_reports_semantic_problems(self):
        self.assertTrue(any('出点' in item
                            for item in EditModel(start=5, end=3).validate(30.0)))
        self.assertTrue(any('旋转' in item
                            for item in EditModel(rotate=45).validate(30.0)))
        self.assertTrue(any('帧率' in item
                            for item in EditModel(fps=0).validate(30.0)))
        self.assertTrue(any('宽度' in item
                            for item in EditModel(width=1).validate(30.0)))
        self.assertTrue(any('裁剪' in item
                            for item in EditModel(crop_w=100).validate(30.0)))
        self.assertTrue(any('速度' in item
                            for item in EditModel(speed=5.0).validate(30.0)))
        self.assertTrue(any('分段' in item
                            for item in EditModel(segment_seconds=0).validate()))
        self.assertEqual(EditModel(start=1, end=2).validate(30.0), [])

    def test_parse_timecode_rejects_negative_out_of_range_and_non_finite(self):
        for text in ('1:-2', '1:99', '1:2:99', '1:60', '1:2:60', '1:2:-3',
                     'inf', '-inf', 'nan', '1:inf', '1:nan', '1e309',
                     '1:2:3:4', '1::3', ':-1', '1:'):
            with self.subTest(text=text):
                self.assertIsNone(parse_timecode(text), repr(text))

    def test_parse_timecode_accepts_valid_values(self):
        self.assertAlmostEqual(parse_timecode('1:02.5'), 62.5)
        self.assertAlmostEqual(parse_timecode('01:02:03.250'), 3723.25)
        self.assertAlmostEqual(parse_timecode('0:59.9'), 59.9)
        self.assertAlmostEqual(parse_timecode('90:30'), 90 * 60 + 30.0)
        self.assertAlmostEqual(parse_timecode('1:2:3.5'), 3723.5)
        self.assertAlmostEqual(parse_timecode('10.5'), 10.5)


# ══════════════════════════════════════════════════════════════════════
# P1 core #14 / P2 core #1：ConvertOptions 校验与 merge_options
# ══════════════════════════════════════════════════════════════════════

class TestConvertOptionsRobustness(unittest.TestCase):

    def test_non_finite_values_are_dropped(self):
        opts = ConvertOptions(
            quality=float('nan'), fps=float('inf'), width=float('inf'),
            height=float('nan'), crop_w=float('inf'), crop_h=float('nan'),
            crop_x=float('inf'), crop_y=float('nan'),
            lookahead=float('inf'))
        self.assertIsNone(opts.quality)
        self.assertIsNone(opts.fps)
        self.assertIsNone(opts.width)
        self.assertIsNone(opts.height)
        self.assertIsNone(opts.crop_w)
        self.assertIsNone(opts.crop_h)
        self.assertIsNone(opts.crop_x)
        self.assertIsNone(opts.crop_y)
        self.assertIsNone(opts.lookahead)

    def test_wrong_types_do_not_raise(self):
        opts = ConvertOptions(
            quality='high', fps='30', width='1920', height='1080',
            crop_w='100', bitrate=5000, audio_bitrate=['1M'],
            codec=['libx264'], preset=3, start_time=10,
            trim_duration=10, rate_control=123, lookahead='deeper')
        self.assertIsNone(opts.quality)
        self.assertIsNone(opts.fps)
        self.assertIsNone(opts.width)
        self.assertIsNone(opts.height)
        self.assertIsNone(opts.crop_w)
        self.assertIsNone(opts.bitrate)
        self.assertIsNone(opts.audio_bitrate)
        self.assertIsNone(opts.codec)
        self.assertIsNone(opts.preset)
        self.assertIsNone(opts.start_time)
        self.assertIsNone(opts.trim_duration)
        self.assertIsNone(opts.rate_control)
        self.assertIsNone(opts.lookahead)

    def test_post_construction_assignment_is_validated(self):
        opts = ConvertOptions()
        opts.fps = float('nan')
        opts.width = '1920'
        opts.quality = 'high'
        opts.bitrate = '5kk'
        opts.start_time = 'bad'
        opts.lookahead = float('inf')
        opts.rate_control = 'BOGUS'
        self.assertIsNone(opts.fps)
        self.assertIsNone(opts.width)
        self.assertIsNone(opts.quality)
        self.assertIsNone(opts.bitrate)
        self.assertIsNone(opts.start_time)
        self.assertIsNone(opts.lookahead)
        self.assertIsNone(opts.rate_control)
        # 合法赋值保持可用
        opts.fps = 30
        opts.width = 1920
        opts.quality = 23
        opts.rate_control = 'VBR'
        opts.lookahead = 32
        self.assertEqual(opts.fps, 30)
        self.assertEqual(opts.width, 1920)
        self.assertEqual(opts.quality, 23)
        self.assertEqual(opts.rate_control, 'vbr')
        self.assertEqual(opts.lookahead, 32)

    def test_merge_options_revalidates_bypassed_fields(self):
        baseline = ConvertOptions(quality=23)
        object.__setattr__(baseline, 'fps', float('inf'))
        override = ConvertOptions()
        object.__setattr__(override, 'width', float('nan'))
        merged = merge_options(baseline, override)
        self.assertEqual(merged.quality, 23)
        self.assertIsNone(merged.fps)
        self.assertIsNone(merged.width)

    def test_merge_options_result_rejects_invalid_assignment(self):
        merged = merge_options(ConvertOptions(quality=23), ConvertOptions())
        merged.fps = float('nan')
        self.assertIsNone(merged.fps)
        merged.quality = 'high'
        self.assertIsNone(merged.quality)


# ══════════════════════════════════════════════════════════════════════
# P2 FFmpeg #12/#13/#14：command_builder
# ══════════════════════════════════════════════════════════════════════

class TestCommandBuilderHardening(unittest.TestCase):

    def setUp(self):
        self.mgr = _Mgr()
        self.builder = CommandBuilder(self.mgr)

    def test_crop_and_scale_are_even_and_clamped(self):
        chain = build_filter_chain(ConvertOptions(
            crop_w=101, crop_h=51, crop_x=5, crop_y=7))
        self.assertEqual(chain, ['crop=100:50:5:7'])
        chain = build_filter_chain(ConvertOptions(width=1921, height=1081))
        self.assertEqual(chain, ['scale=1920:1080'])
        chain = build_filter_chain(ConvertOptions(width=10000, height=10000))
        self.assertEqual(chain, [f'scale={MAX_FILTER_DIM}:{MAX_FILTER_DIM}'])
        chain = build_filter_chain(ConvertOptions(width=1))
        # 未指定的一边用 -2（就近取偶数），保证 libx264/x265 不会因奇数尺寸失败
        self.assertEqual(chain, ['scale=2:-2'])
        self.assertEqual(build_transform_filters(ConvertOptions(
            crop_w=1, crop_h=1)), ['crop=2:2:0:0'])

    def test_invalid_fps_or_dimensions_do_not_leak_into_filters(self):
        opts = ConvertOptions()
        object.__setattr__(opts, 'fps', float('nan'))
        object.__setattr__(opts, 'width', float('inf'))
        object.__setattr__(opts, 'height', 'tall')
        self.assertEqual(build_filter_chain(opts), [])
        object.__setattr__(opts, 'fps', 29.97)
        self.assertEqual(build_filter_chain(opts), ['fps=29.97'])

    def test_gif_and_image_dims_are_even_and_clamped(self):
        gif = self.builder.build_gif_opts(
            ConvertOptions(width=321, height=281, fps=10, quality=8))
        vf = gif[gif.index('-vf') + 1]
        self.assertIn('scale=320:280:flags=lanczos', vf)
        self.assertIn('fps=10', vf)
        image = self.builder.build_image_opts(
            '.jpg', ConvertOptions(width=101, height=51, quality=85))
        self.assertIn('scale=100:50:flags=lanczos',
                      image[image.index('-vf') + 1])

    def test_map_gpu_preset_dispatches_by_codec_family(self):
        self.mgr.gpu_type = 'nvidia'
        self.assertEqual(self.builder.map_gpu_preset('medium'), 'p5')
        self.assertEqual(
            self.builder.map_gpu_preset('medium', 'h264_amf'), 'balanced')
        self.assertEqual(
            self.builder.map_gpu_preset('medium', 'h264_qsv'), 'medium')
        self.assertEqual(
            self.builder.map_gpu_preset('medium', 'hevc_nvenc'), 'p5')
        self.assertIsNone(
            self.builder.map_gpu_preset('medium', 'h264_videotoolbox'))
        self.assertIsNone(
            self.builder.map_gpu_preset('medium', 'h264_vaapi'))

    def test_explicit_hardware_codec_without_gpu_falls_back_to_software(self):
        self.mgr.gpu_type = 'nvidia'
        opts = ConvertOptions(codec='h264_nvenc', quality=20,
                              preset='medium', use_gpu=False)
        args = self.builder.build_video_opts('.mp4', opts)
        self.assertEqual(_value_after(args, '-c:v'), 'libx264')
        self.assertIn('-crf', args)
        self.assertNotIn('-cq', args)
        self.assertNotIn('-rc', args)
        self.assertNotIn('-rc-lookahead', args)

    def test_explicit_vaapi_without_gpu_has_no_hardware_args(self):
        self.mgr.gpu_type = 'vaapi'
        opts = ConvertOptions(codec='h264_vaapi', quality=23,
                              preset='medium', use_gpu=False)
        args = self.builder.build_video_opts('.mp4', opts)
        self.assertEqual(_value_after(args, '-c:v'), 'libx264')
        self.assertNotIn('-qp', args)
        self.assertNotIn('-rc_mode', args)
        self.assertNotIn('-global_quality', args)
        self.assertNotIn('hwupload', ' '.join(args))
        self.assertNotIn('-vaapi_device', args)

    def test_explicit_vaapi_with_gpu_uploads_frames(self):
        self.mgr.gpu_type = 'vaapi'
        opts = ConvertOptions(codec='h264_vaapi', quality=23,
                              use_gpu=True, width=640, height=360)
        args = self.builder.build_video_opts('.mp4', opts)
        self.assertEqual(_value_after(args, '-c:v'), 'h264_vaapi')
        vf = _value_after(args, '-vf')
        self.assertTrue(vf.endswith('format=nv12,hwupload'))
        self.assertIn('-qp', args)

    def test_img_to_video_explicit_hardware_without_gpu_uses_libx264(self):
        self.mgr.gpu_type = 'vaapi'
        opts = ConvertOptions(codec='h264_vaapi', quality=23,
                              trim_duration='5', use_gpu=False)
        cmd = self.builder.build_img_to_video_cmd(
            'in.png', opts, ['/fake/ffmpeg', '-y'])
        self.assertEqual(_value_after(cmd, '-c:v'), 'libx264')
        self.assertIn('yuv420p', cmd)
        self.assertNotIn('hwupload', ' '.join(cmd))

    def test_nan_quality_does_not_reach_encoder(self):
        opts = ConvertOptions()
        object.__setattr__(opts, 'quality', float('nan'))
        args = self.builder.build_video_opts('.mp4', opts)
        self.assertNotIn('-crf', args)
        self.assertNotIn('-cq', args)


# ══════════════════════════════════════════════════════════════════════
# P1 core #12/#14 + P2 core #14：preview_pipeline
# ══════════════════════════════════════════════════════════════════════

class TestLibmpvPathIsolation(unittest.TestCase):

    def test_cwd_libmpv_is_not_loaded(self):
        with tempfile.TemporaryDirectory(prefix='mediaconverter-cwd-') as cwd, \
                tempfile.TemporaryDirectory(prefix='mediaconverter-prog-') as prog:
            libdir = Path(cwd) / 'libmpv'
            libdir.mkdir()
            name = preview_module._libmpv_names()[0]
            (libdir / name).write_bytes(b'not-a-real-library')
            saved = os.getcwd()
            try:
                os.chdir(cwd)
                with patch.object(preview_module, 'program_dir',
                                  return_value=Path(prog)), \
                        patch.dict(os.environ, {}, clear=False):
                    os.environ.pop('MEDIACONVERTER_MPV_LIB', None)
                    self.assertIsNone(preview_module.local_libmpv_path())
            finally:
                os.chdir(saved)

    def test_program_dir_libmpv_is_found(self):
        with tempfile.TemporaryDirectory(prefix='mediaconverter-prog-') as prog:
            libdir = Path(prog) / 'libmpv'
            libdir.mkdir()
            library = libdir / preview_module._libmpv_names()[0]
            library.write_bytes(b'x')
            with patch.object(preview_module, 'program_dir',
                              return_value=Path(prog)), \
                    patch.dict(os.environ, {}, clear=False):
                os.environ.pop('MEDIACONVERTER_MPV_LIB', None)
                self.assertEqual(preview_module.local_libmpv_path(),
                                 str(library.resolve()))

    def test_env_override_file_is_found(self):
        with tempfile.TemporaryDirectory(prefix='mediaconverter-env-') as tmp:
            library = Path(tmp) / 'custom-libmpv.dll'
            library.write_bytes(b'x')
            with patch.object(preview_module, 'program_dir',
                              return_value=Path(tmp) / 'empty'), \
                    patch.dict(os.environ,
                               {'MEDIACONVERTER_MPV_LIB': str(library)}):
                self.assertEqual(preview_module.local_libmpv_path(),
                                 str(library.resolve()))

    def test_find_library_is_restored_when_import_fails(self):
        original = ctypes.util.find_library
        real_import = builtins.__import__
        observed = {}

        def fake_import(name, *args, **kwargs):
            if name == 'mpv':
                observed['mpv'] = ctypes.util.find_library('mpv')
                observed['other'] = ctypes.util.find_library('not-a-real-lib-xyz')
                raise ImportError('no mpv in test')
            return real_import(name, *args, **kwargs)

        with patch('builtins.__import__', side_effect=fake_import):
            with self.assertRaises(ImportError):
                preview_module._import_mpv_with_dir('/fake/libmpv')
        self.assertEqual(observed['mpv'], '/fake/libmpv')
        self.assertIsNone(observed['other'])
        self.assertIs(ctypes.util.find_library, original)

    def test_find_library_patch_is_serialized_across_threads(self):
        original = ctypes.util.find_library
        real_import = builtins.__import__
        guard = threading.Lock()
        state = {'active': 0, 'max_active': 0, 'seen': []}

        def fake_import(name, *args, **kwargs):
            if name != 'mpv':
                return real_import(name, *args, **kwargs)
            with guard:
                state['active'] += 1
                state['max_active'] = max(state['max_active'], state['active'])
                state['seen'].append(ctypes.util.find_library('mpv'))
            time.sleep(0.03)
            with guard:
                state['active'] -= 1
            raise ImportError('no mpv in test')

        failures = []

        def worker():
            try:
                preview_module._import_mpv_with_dir('/fake/libmpv')
            except ImportError as exc:
                failures.append(exc)

        with patch('builtins.__import__', side_effect=fake_import):
            threads = [threading.Thread(target=worker) for _ in range(3)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(5)
        self.assertEqual(len(failures), 3)
        self.assertEqual(state['max_active'], 1, 'patch→import→还原必须串行')
        self.assertEqual(state['seen'], ['/fake/libmpv'] * 3)
        self.assertIs(ctypes.util.find_library, original)

    def test_local_library_failure_maps_to_preview_unavailable(self):
        with patch.object(preview_module, 'local_libmpv_path',
                          return_value='/fake/libmpv'), \
                patch.dict(sys.modules, {'mpv': None}):
            with self.assertRaises(PreviewUnavailable):
                preview_module._load_mpv()
            self.assertFalse(preview_module.mpv_available())


class _BlockingPlayer:
    """time_pos 读取阻塞的假 player：验证 close 与属性调用互斥。"""

    def __init__(self):
        self.entered = threading.Event()
        self.release = threading.Event()
        self.terminated = False
        self._attrs = {'time_pos': 5.0, 'pause': True, 'duration': 10.0}

    def __getattr__(self, name):
        if name == 'time_pos':
            self.entered.set()
            self.release.wait(5)
            return 5.0
        if name in self._attrs:
            return self._attrs[name]
        raise AttributeError(name)

    def __setattr__(self, name, value):
        if name in ('entered', 'release', 'terminated', '_attrs'):
            object.__setattr__(self, name, value)
            return
        if name in self._attrs:
            self._attrs[name] = value
            return
        object.__setattr__(self, name, value)

    def terminate(self):
        self.terminated = True


class TestPreviewPipelineLocking(unittest.TestCase):

    def test_close_waits_for_inflight_mpv_call(self):
        player = _BlockingPlayer()
        pipeline = PreviewPipeline(player)
        values = []
        reader = threading.Thread(target=lambda: values.append(pipeline.time_pos))
        reader.start()
        self.assertTrue(player.entered.wait(2), '属性读取未进入 mpv')
        closer = threading.Thread(target=pipeline.close)
        closer.start()
        time.sleep(0.08)
        self.assertFalse(player.terminated,
                         'close() 不能在属性调用进行中并发 terminate')
        player.release.set()
        reader.join(5)
        closer.join(5)
        self.assertEqual(values, [5.0])
        self.assertTrue(player.terminated)
        self.assertTrue(pipeline.closed)
        self.assertIsNone(pipeline.player)

    def test_methods_after_close_are_safe_and_idempotent(self):
        player = _BlockingPlayer()
        pipeline = PreviewPipeline(player)
        pipeline.close()
        pipeline.close()
        self.assertFalse(pipeline.open('x.mp4'))
        self.assertFalse(pipeline.seek(1.0))
        self.assertFalse(pipeline.apply_model(EditModel(crop_w=10, crop_h=10)))
        self.assertFalse(pipeline.apply_quality('smooth'))
        self.assertEqual(pipeline.time_pos, 0.0)


# ══════════════════════════════════════════════════════════════════════
# P2 core #12：loudnorm 信任边界
# ══════════════════════════════════════════════════════════════════════

class TestLoudnormTrustBoundary(unittest.TestCase):

    REAL = ('[Parsed_loudnorm_0 @ 0x1] \n{\n'
            '\t"input_i" : "-21.75",\n\t"input_tp" : "-17.81",\n'
            '\t"input_lra" : "0.00",\n\t"input_thresh" : "-31.75",\n'
            '\t"output_i" : "-16.05",\n\t"target_offset" : "0.05"\n}\n')

    def test_metadata_json_before_real_block_does_not_win(self):
        fake = ('  Metadata:\n    comment : '
                '{"input_i": "-5.00", "input_tp": "0.00"}\n')
        result = parse_loudnorm(fake + self.REAL)
        self.assertAlmostEqual(result['input_i'], -21.75)
        self.assertAlmostEqual(result['input_tp'], -17.81)

    def test_last_complete_object_wins(self):
        text = ('{"input_i": "-1.00"} noise {"input_i": "-2.00", '
                '"input_tp": "-3.00"}')
        result = parse_loudnorm(text)
        self.assertAlmostEqual(result['input_i'], -2.0)
        self.assertAlmostEqual(result['input_tp'], -3.0)

    def test_nested_object_is_not_treated_as_loudnorm_block(self):
        result = parse_loudnorm('{"meta": {"input_i": "-1.00"}}')
        for value in result.values():
            self.assertIsNone(value)

    def test_large_input_only_scans_tail(self):
        huge_prefix = 'x' * (MAX_LOUDNORM_LOG_CHARS + 100)
        result = parse_loudnorm(huge_prefix + self.REAL)
        self.assertAlmostEqual(result['input_i'], -21.75)
        huge_suffix = self.REAL + 'y' * (MAX_LOUDNORM_LOG_CHARS + 100)
        result = parse_loudnorm(huge_suffix)
        for value in result.values():
            self.assertIsNone(value)

    def test_non_string_or_broken_input_is_safe(self):
        for text in (None, 123, '', '{}', '{"input_i": "-1",}',  # 尾逗号非法
                     '{"input_i": NaN}'):
            with self.subTest(text=text):
                result = parse_loudnorm(text)
                self.assertEqual(set(result), {
                    'input_i', 'input_tp', 'input_lra', 'input_thresh'})


# ══════════════════════════════════════════════════════════════════════
# P2 core #8：雪碧图子进程 / 回调异常
# ══════════════════════════════════════════════════════════════════════

class _FakeStream:
    def __init__(self):
        self.closed = False
        self.close_calls = 0

    def close(self):
        self.closed = True
        self.close_calls += 1


class _FakeProcess:
    """可注入 communicate 行为的假子进程"""

    def __init__(self, communicate_side_effect, timeout_kill=True):
        self._communicate = communicate_side_effect
        self._timeout_kill = timeout_kill
        self.returncode = None
        self.terminated = False
        self.killed = False
        self.wait_calls = []
        self.stdin = _FakeStream()
        self.stdout = _FakeStream()
        self.stderr = _FakeStream()

    def poll(self):
        return self.returncode

    def communicate(self, timeout=None):
        return self._communicate(self, timeout)

    def terminate(self):
        self.terminated = True
        if self.returncode is None:
            self.returncode = -15

    def kill(self):
        self.killed = True
        if self.returncode is None:
            self.returncode = -9

    def wait(self, timeout=None):
        self.wait_calls.append(timeout)
        if self.returncode is None:
            self.returncode = 0
        return self.returncode


class TestSpritesProcessReaping(unittest.TestCase):

    def _generator(self):
        ended = []
        return SpriteGenerator(ffmpeg_path='/fake/ffmpeg',
                               process_start=lambda proc: None,
                               process_end=ended.append), ended

    def test_exception_path_kills_reaps_and_closes_pipes(self):
        generator, ended = self._generator()

        def raise_os(_proc, _timeout):
            raise OSError('broken pipe')

        proc = _FakeProcess(raise_os)
        with patch('core.sprites.subprocess.Popen', return_value=proc):
            returncode, _stdout, stderr = generator._execute(['ffmpeg'], 5.0)
        self.assertIsNone(returncode)
        self.assertIn('broken pipe', stderr)
        self.assertTrue(proc.killed or proc.terminated)
        self.assertTrue(proc.wait_calls)
        self.assertTrue(proc.stderr.closed)
        self.assertTrue(proc.stdout.closed)
        self.assertEqual(ended, [proc])
        self.assertIsNone(generator._process)

    def test_arbitrary_runtime_error_also_reaps(self):
        generator, ended = self._generator()

        def raise_runtime(_proc, _timeout):
            raise RuntimeError('callback exploded')

        proc = _FakeProcess(raise_runtime)
        with patch('core.sprites.subprocess.Popen', return_value=proc):
            returncode, _stdout, stderr = generator._execute(['ffmpeg'], 5.0)
        self.assertIsNone(returncode)
        self.assertIn('callback exploded', stderr)
        self.assertTrue(proc.killed or proc.terminated)
        self.assertEqual(ended, [proc])
        self.assertIsNone(generator._process)

    def test_timeout_path_kills_and_reaps(self):
        generator, ended = self._generator()
        calls = []

        def timeout_then_ok(proc, timeout):
            calls.append(timeout)
            if len(calls) == 1:
                raise subprocess.TimeoutExpired(cmd='ffmpeg', timeout=timeout,
                                                output='partial-out',
                                                stderr='partial-err')
            return 'late-out', 'late-err'

        proc = _FakeProcess(timeout_then_ok)
        with patch('core.sprites.subprocess.Popen', return_value=proc):
            returncode, _stdout, stderr = generator._execute(['ffmpeg'], 1.0)
        self.assertIsNone(returncode)
        self.assertTrue(proc.killed)
        self.assertEqual(stderr, 'late-err')
        self.assertEqual(len(calls), 2)
        self.assertEqual(ended, [proc])

    def test_cancel_between_popen_and_registration_is_honoured(self):
        generator, ended = self._generator()
        generator.cancel()
        proc = _FakeProcess(lambda _p, _t: ('', ''))
        with patch('core.sprites.subprocess.Popen', return_value=proc):
            returncode, stdout, stderr = generator._execute(['ffmpeg'], 5.0)
        self.assertIsNone(returncode)
        self.assertEqual((stdout, stderr), ('', ''))
        self.assertTrue(proc.terminated or proc.killed)
        self.assertEqual(ended, [proc])

    def test_keyframe_provider_arbitrary_exception_falls_back(self):
        generator = SpriteGenerator(ffmpeg_path='/fake/ffmpeg')
        for error in (KeyError('boom'), ZeroDivisionError('boom'),
                      RuntimeError('boom')):
            with self.subTest(error=type(error).__name__):
                times, step = generator._keyframe_plan(
                    'video.mp4', lambda _video, err=error: (_ for _ in ()).throw(err))
                self.assertEqual((times, step), ((), 1))


# ══════════════════════════════════════════════════════════════════════
# P2 core #11：临时文件清理与启动清理
# ══════════════════════════════════════════════════════════════════════

class TestTmpCleanup(unittest.TestCase):

    def test_cleanup_plan_deletes_only_tmp_files(self):
        with temp_data_root() as root:
            subs = root / 'tmp' / 'subs'
            subs.mkdir(parents=True)
            inside = subs / 'ok.srt'
            inside.write_text('x', encoding='utf-8')
            outside = root / 'user.txt'
            outside.write_text('keep', encoding='utf-8')
            subdir = subs / 'nested'
            subdir.mkdir()
            plan = type('Plan', (), {'cleanup_files': [
                str(inside), str(outside), str(subdir),
                str(subs / '..' / '..' / 'user.txt'),
            ]})()
            cleanup_plan(plan)
            self.assertFalse(inside.exists())
            self.assertTrue(outside.exists())
            self.assertTrue(subdir.exists())
            self.assertEqual(plan.cleanup_files, [])

    def test_cleanup_plan_skips_symlink(self):
        with temp_data_root() as root:
            subs = root / 'tmp' / 'subs'
            subs.mkdir(parents=True)
            outside = root / 'precious.txt'
            outside.write_text('keep', encoding='utf-8')
            link = subs / 'link.srt'
            if not _try_symlink(link, outside):
                self.skipTest('当前环境无法创建符号链接')
            plan = type('Plan', (), {'cleanup_files': [str(link)]})()
            cleanup_plan(plan)
            self.assertTrue(outside.exists(), '符号链接目标不能被删除')
            self.assertTrue(link.is_symlink(), '符号链接本身也应跳过')
            self.assertEqual(plan.cleanup_files, [])

    def test_cleanup_stale_subs_removes_only_old_regular_files(self):
        with temp_data_root() as root:
            subs = root / 'tmp' / 'subs'
            subs.mkdir(parents=True)
            old = subs / 'old.srt'
            old.write_text('x', encoding='utf-8')
            new = subs / 'new.srt'
            new.write_text('x', encoding='utf-8')
            now = time.time()
            old_time = now - (STALE_TMP_HOURS + 1) * 3600
            os.utime(old, (old_time, old_time))
            removed = cleanup_stale(now=now)
            self.assertEqual(removed, 1)
            self.assertFalse(old.exists())
            self.assertTrue(new.exists())

    def test_cleanup_stale_subs_rejects_symlinked_root(self):
        with temp_data_root() as root:
            outside_dir = root / 'outside'
            outside_dir.mkdir()
            precious = outside_dir / 'precious.srt'
            precious.write_text('keep', encoding='utf-8')
            old_time = time.time() - (STALE_TMP_HOURS + 1) * 3600
            os.utime(precious, (old_time, old_time))
            subs = root / 'tmp' / 'subs'
            subs.parent.mkdir(parents=True, exist_ok=True)
            if not _try_symlink(subs, outside_dir):
                self.skipTest('当前环境无法创建符号链接')
            self.assertEqual(cleanup_stale(), 0)
            self.assertTrue(precious.exists())

    def test_cleanup_stale_subs_missing_dir_returns_zero(self):
        with temp_data_root():
            self.assertEqual(cleanup_stale(), 0)
            self.assertEqual(cleanup_stale(max_age_hours=float('nan')), 0)

    def test_sprites_cleanup_stale_removes_only_old_entries(self):
        with temp_data_root() as root:
            base = root / 'tmp' / 'sprites'
            base.mkdir(parents=True)
            old_dir = base / 'old'
            old_dir.mkdir()
            (old_dir / 'a.jpg').write_bytes(b'x')
            new_dir = base / 'new'
            new_dir.mkdir()
            (new_dir / 'a.jpg').write_bytes(b'x')
            now = time.time()
            old_time = now - (STALE_SPRITE_HOURS + 1) * 3600
            os.utime(old_dir, (old_time, old_time))
            removed = cleanup_stale_sprites(now=now)
            self.assertEqual(removed, 1)
            self.assertFalse(old_dir.exists())
            self.assertTrue(new_dir.exists())

    def test_sprites_cleanup_stale_skips_symlink_entries(self):
        with temp_data_root() as root:
            base = root / 'tmp' / 'sprites'
            base.mkdir(parents=True)
            outside_dir = root / 'outside-sprites'
            outside_dir.mkdir()
            precious = outside_dir / 'a.jpg'
            precious.write_bytes(b'x')
            old_time = time.time() - (STALE_SPRITE_HOURS + 1) * 3600
            os.utime(outside_dir, (old_time, old_time))
            os.utime(precious, (old_time, old_time))
            link = base / 'linked'
            if not _try_symlink(link, outside_dir):
                self.skipTest('当前环境无法创建符号链接')
            self.assertEqual(cleanup_stale_sprites(), 0)
            self.assertTrue(precious.exists())
            self.assertTrue(link.is_symlink())

    def test_cleanup_sprites_skips_symlink_target(self):
        with temp_data_root() as root:
            base = root / 'tmp' / 'sprites'
            base.mkdir(parents=True)
            outside_dir = root / 'outside-sprites'
            outside_dir.mkdir()
            precious = outside_dir / 'a.jpg'
            precious.write_bytes(b'x')
            link = base / 'linked'
            if not _try_symlink(link, outside_dir):
                self.skipTest('当前环境无法创建符号链接')
            cleanup_sprites(link)
            self.assertTrue(precious.exists())
            self.assertTrue(link.is_symlink())


# ══════════════════════════════════════════════════════════════════════
# P2 core #1（target_size 非有限输入防御）
# ══════════════════════════════════════════════════════════════════════

class TestTargetSizeNonFinite(unittest.TestCase):

    def test_non_finite_or_invalid_inputs_return_floor(self):
        cases = [
            (float('nan'), 100), (60, float('nan')),
            (float('inf'), 100), (60, float('inf')),
            (60, 'abc'), ('abc', 100), (60, 1e308),
        ]
        for duration, target in cases:
            with self.subTest(duration=duration, target=target):
                self.assertEqual(
                    target_size_to_bitrate(duration, target), MIN_VIDEO_KBPS)
        self.assertEqual(
            target_size_to_bitrate(float('nan'), 100, floor_kbps=256), 256)


if __name__ == '__main__':
    unittest.main()
