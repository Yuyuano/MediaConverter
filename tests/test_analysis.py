"""视频分析模块（core/analysis.py）的纯逻辑单元测试（不启动子进程 / 不联网）。"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

from core.analysis import (  # noqa: E402
    ANALYSIS_KINDS,
    _format_time,
    build_analysis_command,
    parse_blackdetect,
    parse_loudnorm,
    parse_scdet,
    parse_silencedetect,
    parse_volumedetect,
    suggest_trim_bounds,
    summarize,
)

FFMPEG = 'ffmpeg'
SOURCE = 'clip.mp4'

#: 真实 FFmpeg loudnorm 的 stderr 片段（前置日志行 + tab 缩进 JSON）
LOUDNORM_LOG = '''[Parsed_loudnorm_0 @ 0000024614d5af80] 
{
\t"input_i" : "-21.75",
\t"input_tp" : "-17.81",
\t"input_lra" : "0.00",
\t"input_thresh" : "-31.75",
\t"output_i" : "-16.05",
\t"output_tp" : "-12.02",
\t"output_lra" : "0.00",
\t"output_thresh" : "-26.05",
\t"normalization_type" : "dynamic",
\t"target_offset" : "0.05"
}
'''


class TestBuildAnalysisCommand(unittest.TestCase):
    """命令构建：参数顺序与滤镜串必须与剪辑页约定一致。"""

    def test_black_and_silence_commands(self):
        self.assertEqual(
            build_analysis_command('black', FFMPEG, SOURCE),
            [FFMPEG, '-hide_banner', '-nostats', '-nostdin', '-i', SOURCE,
             '-vf', 'blackdetect=d=0.5:pix_th=0.10', '-an',
             '-f', 'null', '-'])
        self.assertEqual(
            build_analysis_command('silence', FFMPEG, SOURCE),
            [FFMPEG, '-hide_banner', '-nostats', '-nostdin', '-i', SOURCE,
             '-af', 'silencedetect=noise=-35dB:d=0.5', '-vn',
             '-f', 'null', '-'])

    def test_scene_volume_loudness_commands(self):
        self.assertEqual(
            build_analysis_command('scene', FFMPEG, SOURCE),
            [FFMPEG, '-hide_banner', '-nostats', '-nostdin', '-i', SOURCE,
             '-vf', 'scdet=threshold=10', '-an', '-f', 'null', '-'])
        self.assertEqual(
            build_analysis_command('volume', FFMPEG, SOURCE),
            [FFMPEG, '-hide_banner', '-nostats', '-nostdin', '-i', SOURCE,
             '-af', 'volumedetect', '-vn', '-f', 'null', '-'])
        self.assertEqual(
            build_analysis_command('loudness', FFMPEG, SOURCE),
            [FFMPEG, '-hide_banner', '-nostats', '-nostdin', '-i', SOURCE,
             '-af', 'loudnorm=I=-16:TP=-1.5:LRA=11:print_format=json',
             '-vn', '-f', 'null', '-'])

    def test_unknown_kind_raises(self):
        self.assertEqual(
            ANALYSIS_KINDS, ('black', 'silence', 'scene', 'volume', 'loudness'))
        for kind in ('', 'video', 'BLACK'):
            with self.assertRaises(ValueError):
                build_analysis_command(kind, FFMPEG, SOURCE)


class TestBlackdetect(unittest.TestCase):
    """blackdetect 日志解析。"""

    LOG = (
        '[Parsed_blackdetect_0 @ 0000024614d5af80] '
        'black_start:0 black_end:2 black_duration:2\n'
        '[Parsed_blackdetect_0 @ 0000024614d5af80] '
        'black_start:12.5 black_end:13.02 black_duration:0.52\n'
    )

    def test_multiple_entries_sorted_and_deduped(self):
        self.assertEqual(parse_blackdetect(self.LOG), [(0.0, 2.0), (12.5, 13.02)])
        duplicated = self.LOG + (
            '[Parsed_blackdetect_0 @ 0x1] '
            'black_start:12.5 black_end:14.0 black_duration:1.5\n')
        self.assertEqual(parse_blackdetect(duplicated), [(0.0, 2.0), (12.5, 14.0)])

    def test_skips_bad_entries(self):
        text = (
            '[x] black_start:5 black_end:bad\n'
            '[x] black_start:oops black_end:6\n'
            '[x] black_start:7\n'
            '[x] noise line without markers\n'
            '[x] black_start:1.5 black_end:2.5 black_duration:1\n'
        )
        self.assertEqual(parse_blackdetect(text), [(1.5, 2.5)])
        self.assertEqual(parse_blackdetect(''), [])


class TestSilencedetect(unittest.TestCase):
    """silencedetect 日志解析（含未闭合区间）。"""

    def test_closed_pairs_sorted(self):
        text = (
            '[Parsed_silencedetect_0 @ 0x1] silence_start: 0\n'
            '[Parsed_silencedetect_0 @ 0x1] '
            'silence_end: 1.000091 | silence_duration: 1.000091\n'
            '[Parsed_silencedetect_0 @ 0x1] silence_start: 5\n'
            '[Parsed_silencedetect_0 @ 0x1] '
            'silence_end: 6.5 | silence_duration: 1.5\n'
        )
        self.assertEqual(parse_silencedetect(text), [(0.0, 1.000091), (5.0, 6.5)])

    def test_unclosed_start_and_unpaired_end(self):
        text = (
            '[Parsed_silencedetect_0 @ 0x1] silence_end: 9.0 '
            '| silence_duration: 1.0\n'
            '[Parsed_silencedetect_0 @ 0x1] silence_start: 2\n'
        )
        self.assertEqual(parse_silencedetect(text), [(2.0, -1.0)])
        self.assertEqual(parse_silencedetect(''), [])


class TestScdet(unittest.TestCase):
    """scdet 日志解析（带 / 不带 score 两种格式）。"""

    def test_with_score_and_variants(self):
        text = (
            '[Parsed_scdet_0 @ 0x1] '
            'lavfi.scd.score: 15.625, lavfi.scd.time: 2\n'
            '[Parsed_scdet_0 @ 0x1] scd.time: 3.5\n'
            '[Parsed_scdet_0 @ 0x1] lavfi.scd.time:4.25\n'
        )
        self.assertEqual(
            parse_scdet(text),
            [(2.0, 15.625), (3.5, 0.0), (4.25, 0.0)])

    def test_skips_bad_entries(self):
        text = (
            '[x] lavfi.scd.score: 10.0\n'
            '[x] lavfi.scd.time: nope\n'
            '[x] noise line\n'
            '[x] lavfi.scd.time:1\n'
        )
        self.assertEqual(parse_scdet(text), [(1.0, 0.0)])
        self.assertEqual(parse_scdet(''), [])


class TestVolumedetect(unittest.TestCase):
    """volumedetect 日志解析。"""

    def test_happy_path(self):
        text = (
            '[Parsed_volumedetect_0 @ 0x1] mean_volume: -21.1 dB\n'
            '[Parsed_volumedetect_0 @ 0x1] max_volume: -17.8 dB\n'
            '[Parsed_volumedetect_0 @ 0x1] histogram_0db: 3\n'
        )
        result = parse_volumedetect(text)
        self.assertEqual(set(result), {'mean_volume', 'max_volume'})
        self.assertAlmostEqual(result['mean_volume'], -21.1)
        self.assertAlmostEqual(result['max_volume'], -17.8)

    def test_missing_and_invalid_fields(self):
        self.assertEqual(parse_volumedetect(''), {
            'mean_volume': None, 'max_volume': None})
        partial = parse_volumedetect('[x] max_volume: -3.0 dB')
        self.assertIsNone(partial['mean_volume'])
        self.assertAlmostEqual(partial['max_volume'], -3.0)
        invalid = parse_volumedetect('[x] mean_volume: nope dB')
        self.assertIsNone(invalid['mean_volume'])


class TestLoudnorm(unittest.TestCase):
    """loudnorm JSON 统计块解析。"""

    def test_realistic_json_block(self):
        result = parse_loudnorm(LOUDNORM_LOG)
        self.assertEqual(set(result), {
            'input_i', 'input_tp', 'input_lra', 'input_thresh',
            'output_i', 'output_tp', 'output_lra', 'target_offset'})
        self.assertAlmostEqual(result['input_i'], -21.75)
        self.assertAlmostEqual(result['input_tp'], -17.81)
        self.assertAlmostEqual(result['input_lra'], 0.0)
        self.assertAlmostEqual(result['input_thresh'], -31.75)
        self.assertAlmostEqual(result['output_i'], -16.05)
        self.assertAlmostEqual(result['output_tp'], -12.02)
        self.assertAlmostEqual(result['output_lra'], 0.0)
        self.assertAlmostEqual(result['target_offset'], 0.05)

    def test_broken_or_missing_json(self):
        expected = {'input_i': None, 'input_tp': None,
                    'input_lra': None, 'input_thresh': None}
        self.assertEqual(parse_loudnorm('no json here'), expected)
        self.assertEqual(
            parse_loudnorm('[Parsed_loudnorm_0 @ 0x1]\n{\n\t"input_i": "-21.75",\n}\n'),
            expected)
        partial = parse_loudnorm('tail {"input_i": "-23.0"} tail')
        self.assertEqual(set(partial), {
            'input_i', 'input_tp', 'input_lra', 'input_thresh'})
        self.assertAlmostEqual(partial['input_i'], -23.0)
        self.assertIsNone(partial['input_tp'])


class TestSuggestTrimBounds(unittest.TestCase):
    """片头 / 片尾裁剪点建议。"""

    def test_leading_black(self):
        self.assertEqual(
            suggest_trim_bounds(30.0, black=[(0.0, 2.0)]), (2.0, 30.0))
        self.assertEqual(
            suggest_trim_bounds(30.0, black=[(0.0, 2.1234)]), (2.123, 30.0))

    def test_trailing_silence_closed_and_unclosed(self):
        self.assertEqual(
            suggest_trim_bounds(30.0, silence=[(28.0, 30.0)]), (0.0, 28.0))
        self.assertEqual(
            suggest_trim_bounds(30.0, silence=[(29.0, -1.0)]), (0.0, 29.0))

    def test_both_sides(self):
        self.assertEqual(
            suggest_trim_bounds(
                30.0,
                black=[(0.0, 2.0)],
                silence=[(28.0, -1.0)]),
            (2.0, 28.0))

    def test_nothing_to_trim_and_threshold(self):
        self.assertEqual(suggest_trim_bounds(30.0), (0.0, 30.0))
        self.assertEqual(
            suggest_trim_bounds(30.0, black=[(10.0, 12.0)]), (0.0, 30.0))
        # 短于 threshold 的空白不参与；降低 threshold 后才会被采用
        self.assertEqual(
            suggest_trim_bounds(30.0, black=[(0.0, 0.3)]), (0.0, 30.0))
        self.assertEqual(
            suggest_trim_bounds(30.0, black=[(0.0, 0.3)], threshold=0.2),
            (0.3, 30.0))

    def test_too_long_blank_and_invalid_duration(self):
        # 黑场吃掉几乎整条素材，剩余 < 0.5 秒 → 放弃裁剪
        self.assertEqual(
            suggest_trim_bounds(10.0, black=[(0.0, 9.8)]), (0.0, 10.0))
        self.assertEqual(suggest_trim_bounds(0.0, black=[(0.0, 1.0)]), (0.0, 0.0))
        self.assertEqual(suggest_trim_bounds(-5.0), (0.0, 0.0))


class TestSummarize(unittest.TestCase):
    """中文报告格式（含空结果与时间格式化）。"""

    def test_black_report_and_format_time(self):
        self.assertEqual(
            summarize('black', [(0.0, 2.0), (12.5, 13.5)]),
            '检测到 2 段黑场\n'
            '  #1 00:00:00.0 → 00:00:02.0（2.0s）\n'
            '  #2 00:00:12.5 → 00:00:13.5（1.0s）')
        self.assertEqual(summarize('black', []), '未检测到黑场')
        self.assertEqual(summarize('black', None), '未检测到黑场')
        self.assertEqual(_format_time(0), '00:00:00.0')
        self.assertEqual(_format_time(65.4), '00:01:05.4')
        self.assertEqual(_format_time(2.0, 2), '00:00:02.00')
        self.assertEqual(_format_time(-3), '00:00:00.0')
        self.assertEqual(_format_time(float('nan')), '00:00:00.0')
        self.assertEqual(_format_time(None), '00:00:00.0')

    def test_silence_report(self):
        self.assertEqual(
            summarize('silence', [(0.0, 1.0), (28.5, -1.0)], 30.0),
            '检测到 2 段静音\n'
            '  #1 00:00:00.0 → 00:00:01.0（1.0s）\n'
            '  #2 00:00:28.5 → 片尾')
        self.assertEqual(summarize('silence', []), '未检测到静音')

    def test_scene_report(self):
        self.assertEqual(
            summarize('scene', [(2.0, 15.625)]),
            '检测到 1 个场景切换点\n  #1 00:00:02.00（score 15.6）')
        self.assertEqual(summarize('scene', []), '未检测到场景切换点')

    def test_volume_report(self):
        image = parse_volumedetect(
            '[Parsed_volumedetect_0 @ 0x1] mean_volume: -21.1 dB\n'
            '[Parsed_volumedetect_0 @ 0x1] max_volume: -17.8 dB\n')
        self.assertEqual(
            summarize('volume', image),
            '平均音量: -21.1 dB / 最大音量: -17.8 dB')
        self.assertEqual(
            summarize('volume', {}), '平均音量: 未知 / 最大音量: 未知')
        self.assertEqual(
            summarize('volume', {'mean_volume': None, 'max_volume': None}),
            '平均音量: 未知 / 最大音量: 未知')

    def test_loudness_report_and_unknown_kind(self):
        self.assertEqual(
            summarize('loudness', parse_loudnorm(LOUDNORM_LOG)),
            '响度分析: 输入 -21.75 LUFS / True Peak -17.81 dBTP / '
            'LRA 0.00 / 阈值 -31.75 LUFS')
        self.assertEqual(
            summarize('loudness', {}),
            '响度分析: 输入 未知 / True Peak 未知 / LRA 未知 / 阈值 未知')
        self.assertEqual(summarize('unknown', []), '')


if __name__ == '__main__':
    unittest.main()
