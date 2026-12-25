#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""真实 FFmpeg 序列 / 拆分导出端到端冒烟（发布前手动跑，不进 CI）。

与 ``scripts/e2e_smoke.py`` 的分工：那只覆盖「单文件格式转换」，完全没有序列 / 拆分 / 分段
链路：``grep`` 那边找不到 split / sequence / segment。而 ``tests/test_split_review.py``
与 ``tests/test_sequence_export.py`` 只断言**命令形状**（不跑真实 FFmpeg），
证明不了「切点前后画面与音轨顺序真的对」。本脚本补这一段：

* 用 lavfi 生成一段**自带判据**的素材——左上角 6 段纯色条 + 6 段单音，
  切点在非关键帧上，导出后按颜色带顺序 / 过零率估频 / 帧数 / 时长核验；
* 覆盖帧对齐切点（0.800s）与非帧对齐切点（0.813s）；
* ``--sweep`` 扫 9 个非帧对齐切点，断言每段仍是 90 帧 / 3.000s；
* ``--info-worker`` 走**真实导入路径**（``InfoWorker`` → ``get_file_summary`` +
  ``get_streams``），回归「有音轨素材被标成静音、拆分后被 anullsrc 覆盖」的 P1。

用法（在项目虚拟环境里跑，需要可用的 ffmpeg / ffprobe）::

    python scripts/e2e_sequence_smoke.py                  # 生成素材 + 两个切点
    python scripts/e2e_sequence_smoke.py --sweep          # 追加 9 切点扫描
    python scripts/e2e_sequence_smoke.py --info-worker    # 追加真实导入路径场景
    python scripts/e2e_sequence_smoke.py --video 样片.mp4 --cut 1.5

退出码 0 表示全部通过，1 表示有失败项。产物落在 ``tmp/e2e-data/tmp/e2e-sequence/``
（gitignore 覆盖），不写项目外目录。
"""
import argparse
import array
import json
import math
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import core.platform_compat as pc                      # noqa: E402
from core import paths                                 # noqa: E402

# 与 e2e_smoke.py 同根：转换 / 导出链路会写 history/，必须钉在 tmp 下，
# 否则跑一次冒烟就往仓库 history/history.json 写真实记录。
paths.override_data_root(paths.program_dir() / 'tmp' / 'e2e-data')

#: 失败项名称（供退出码与汇总使用）
FAILED = []

#: 判据素材：3s、640x360@30fps、6 段 0.5s 纯色条 + 6 段 0.5s 单音
SOURCE_DURATION = 3.0
SOURCE_WIDTH = 640
SOURCE_HEIGHT = 360
SOURCE_FPS = 30.0
SOURCE_FRAMES = int(SOURCE_DURATION * SOURCE_FPS)      # 90
BAND_SECONDS = 0.5
BAND_COLORS = {
    'red': (255, 0, 0), 'lime': (0, 255, 0), 'blue': (0, 0, 255),
    'yellow': (255, 255, 0), 'magenta': (255, 0, 255), 'cyan': (0, 255, 255),
}
BAND_ORDER = ('red', 'lime', 'blue', 'yellow', 'magenta', 'cyan')
TONE_ORDER = (300, 600, 900, 1200, 1500, 1800)
#: 每帧 0.5s / 30fps = 15 帧
EXPECTED_BANDS = [color for color in BAND_ORDER
                  for _ in range(int(BAND_SECONDS * SOURCE_FPS))]
#: 切点扫描（非帧对齐优先；0.333 / 0.777 等落在帧边界之外）
SWEEP_CUTS = (0.1, 0.25, 0.333, 0.4, 0.777, 0.813, 1.234, 1.999, 2.345)


def _prepare_stdio() -> None:
    """标准输出切成 UTF-8 且永不因编码崩溃（Windows 控制台默认 cp936）。"""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding='utf-8', errors='replace')
        except (AttributeError, OSError, ValueError):
            pass


def check(name: str, ok: bool, detail: str = '') -> bool:
    """打印一条断言结果并记录失败项。"""
    mark = 'PASS' if ok else 'FAIL'
    print(f'[{mark}] {name}' + (f' — {detail}' if detail else ''))
    if not ok:
        FAILED.append(name)
    return bool(ok)


def _run(cmd, **kwargs) -> subprocess.CompletedProcess:
    """统一带 no_window_kwargs 的子进程调用（Windows 不弹控制台）。"""
    return subprocess.run([str(part) for part in cmd], capture_output=True,
                          text=True, encoding='utf-8', errors='replace',
                          **pc.no_window_kwargs(), **kwargs)


# ── 判据素材 ────────────────────────────────────────────────
def _band_filter() -> str:
    """6 段 drawbox：左上角 160x72 纯色条，按时间切换。"""
    boxes = []
    for index, color in enumerate(BAND_ORDER):
        start = index * BAND_SECONDS
        end = start + BAND_SECONDS
        if index == 0:
            enable = f'lt(t,{end})'
        elif index == len(BAND_ORDER) - 1:
            enable = f'gte(t,{start})'
        else:
            enable = f'gte(t,{start})*lt(t,{end})'
        boxes.append(f'drawbox=x=0:y=0:w=160:h=72:color={color}:t=fill:'
                     f"enable='{enable}'")
    return ','.join(boxes)


def make_test_media(ffmpeg: str, target: Path) -> bool:
    """生成判据素材：色条按时间切换 + 音阶 + 非 0.8s 对齐的关键帧（-g 60）。"""
    target.parent.mkdir(parents=True, exist_ok=True)
    result = _run([
        ffmpeg, '-y', '-hide_banner', '-loglevel', 'error',
        '-f', 'lavfi',
        '-i', f'testsrc=size={SOURCE_WIDTH}x{SOURCE_HEIGHT}:rate=30:'
              f'duration={SOURCE_DURATION}',
        '-f', 'lavfi',
        '-i', 'aevalsrc=0.35*sin(2*PI*(300+300*floor(t/0.5))*t):s=48000:d=3',
        '-vf', _band_filter(),
        '-map', '0:v:0', '-map', '1:a:0',
        '-c:v', 'libx264', '-preset', 'veryfast', '-crf', '18',
        '-pix_fmt', 'yuv420p', '-g', '60', '-keyint_min', '60',
        '-sc_threshold', '0', '-r', '30',
        '-c:a', 'aac', '-b:a', '128k', '-ar', '48000', '-ac', '2',
        '-t', str(SOURCE_DURATION), '-movflags', '+faststart', target,
    ])
    if result.returncode != 0:
        print('生成素材失败:', (result.stderr or '').strip()[-800:])
    return result.returncode == 0


# ── ffprobe / 解码 ──────────────────────────────────────────
def ffprobe_json(ffprobe: str, path: Path, extra) -> dict:
    result = _run([ffprobe, '-v', 'error', *extra, '-of', 'json', path])
    if result.returncode != 0:
        raise RuntimeError(f'ffprobe 失败: {(result.stderr or "").strip()[-500:]}')
    return json.loads(result.stdout or '{}')


def video_info(ffprobe: str, path: Path) -> dict:
    data = ffprobe_json(ffprobe, path, [
        '-select_streams', 'v:0', '-count_frames', '-show_entries',
        'stream=codec_name,width,height,nb_read_frames,avg_frame_rate'])
    stream = (data.get('streams') or [{}])[0]
    fmt = ffprobe_json(ffprobe, path, ['-show_entries', 'format=duration'])
    stream['format_duration'] = float((fmt.get('format') or {})
                                      .get('duration') or 0.0)
    return stream


def audio_info(ffprobe: str, path: Path) -> dict:
    data = ffprobe_json(ffprobe, path, [
        '-select_streams', 'a:0', '-show_entries',
        'stream=codec_name,sample_rate,channels,duration'])
    return (data.get('streams') or [{}])[0]


def decode_audio_mono(ffmpeg: str, path: Path, sample_rate: int = 48000):
    """解码成单声道 f32le PCM 样本（用于 rms / 过零率估频）。"""
    result = subprocess.run(
        [str(ffmpeg), '-v', 'error', '-i', str(path), '-vn', '-ac', '1',
         '-ar', str(sample_rate), '-f', 'f32le', '-'],
        capture_output=True, **pc.no_window_kwargs())
    if result.returncode != 0:
        raise RuntimeError(result.stderr.decode('utf-8', 'replace')[-500:])
    samples = array.array('f')
    samples.frombytes(result.stdout[:len(result.stdout) // 4 * 4])
    return samples


def decode_rgb_frames(ffmpeg: str, path: Path, width: int = 160,
                      height: int = 90):
    """解码成 rgb24 帧列表（缩到 160x90，够判色带顺序）。"""
    result = subprocess.run(
        [str(ffmpeg), '-v', 'error', '-i', str(path), '-an', '-vf',
         f'scale={width}:{height}:flags=area', '-f', 'rawvideo',
         '-pix_fmt', 'rgb24', '-'],
        capture_output=True, **pc.no_window_kwargs())
    if result.returncode != 0:
        raise RuntimeError(result.stderr.decode('utf-8', 'replace')[-500:])
    size = width * height * 3
    data = result.stdout
    return [data[i:i + size] for i in range(0, len(data) - size + 1, size)]


def rms(samples, sample_rate: int, start: float, end: float) -> float:
    lo = max(0, int(round(start * sample_rate)))
    hi = min(len(samples), int(round(end * sample_rate)))
    if hi <= lo:
        return 0.0
    return math.sqrt(sum(value * value for value in samples[lo:hi]) / (hi - lo))


def tone_frequency(samples, sample_rate: int, start: float, end: float,
                   hysteresis: float = 0.05) -> float:
    """过零率估频（带滞回抗 AAC 噪声）；纯音一个周期过零 2 次。"""
    lo = max(0, int(round(start * sample_rate)))
    hi = min(len(samples), int(round(end * sample_rate)))
    sign = 0
    crossings = 0
    for value in samples[lo:hi]:
        if value > hysteresis:
            current = 1
        elif value < -hysteresis:
            current = -1
        else:
            continue
        if sign and current != sign:
            crossings += 1
        sign = current
    duration = (hi - lo) / sample_rate
    return crossings / (2.0 * duration) if duration > 0 else 0.0


def classify_band(pixel: bytes) -> str:
    red, green, blue = pixel[0], pixel[1], pixel[2]
    return min(BAND_COLORS,
               key=lambda name: (red - BAND_COLORS[name][0]) ** 2
               + (green - BAND_COLORS[name][1]) ** 2
               + (blue - BAND_COLORS[name][2]) ** 2)


def band_sequence(frames, width: int = 160, height: int = 90):
    """取左上角色条中心像素（缩放后约 x=10,y=5）判色。"""
    offset = (5 * width + 10) * 3
    return [classify_band(frame[offset:offset + 3]) for frame in frames]


# ── 导出与核验 ──────────────────────────────────────────────
def build_clip(src: Path, summary: dict):
    """按探测结果造一个覆盖整段源的 SequenceClip（音轨信息取自 streams）。"""
    from core.sequence import SequenceClip

    streams = summary.get('streams') or []
    audio = next((stream for stream in streams
                  if str(stream.get('type') or '') == 'audio'), None)
    duration = float(summary.get('duration') or 0.0)
    return SequenceClip(
        source=str(src), duration=duration, start=0.0, end=duration,
        width=int(summary.get('width') or 0),
        height=int(summary.get('height') or 0),
        fps=float(summary.get('fps') or 0.0),
        has_audio=audio is not None or bool(summary.get('audio_codec')),
        audio_codec=str(summary.get('audio_codec')
                        or (audio or {}).get('codec') or ''))


def tone_probe_windows(cut, margin: float = 0.05,
                       length: float = 0.24) -> list:
    """为每个音阶波段挑一个**不跨切点**的取样窗口。

    切点会把所在波段切成两截，跨切点的窗口同时含两段波形，过零率估频会得到
    两段之间的伪频率（实测 cut=1.234 时 900Hz 被读成 787Hz）。因此每个波段
    按「切点左侧 / 右侧」各算一个可用区间，收缩 margin 后取较长的那截，
    窗口长度不超过该区间；两截都太短（<0.12s，估频不稳定）时跳过该波段。

    Returns:
        list: ``(expect_hz, start, window_length)``；跳过的不出现在结果里
    """
    windows = []
    for index, expect_hz in enumerate(TONE_ORDER):
        band_start = index * BAND_SECONDS
        band_end = band_start + BAND_SECONDS
        regions = [(band_start, band_end)]
        if cut is not None and band_start < cut < band_end:
            regions = [(band_start, cut), (cut, band_end)]
        best = None
        for low, high in regions:
            low += margin
            high -= margin
            span = high - low
            if span < 0.12:
                continue
            if best is None or span > best[1] - best[0]:
                best = (low, high)
        if best is None:
            continue
        span = best[1] - best[0]
        size = min(length, span)
        start = best[0] + (span - size) / 2
        windows.append((expect_hz, start, size))
    return windows


def export_and_verify(converter, ffmpeg: str, ffprobe: str, src: Path,
                      cut, out: Path, model, expected_frames: int,
                      expected_duration: float, verify_media: bool) -> bool:
    """切分 → build_sequence_plan → 执行 → 核验，返回是否通过。"""
    from core.sequence import Sequence
    from core.sequence_export import build_sequence_plan

    summary = converter.get_file_summary(str(src))
    if not summary.get('valid'):
        check(f'探测素材 {src.name}', False, f'summary={summary}')
        return False
    summary.setdefault('streams', converter.get_streams(str(src)))

    clip = build_clip(src, summary)
    sequence = Sequence([clip])
    if cut is not None:
        if sequence.split_at(cut) is None:
            check(f'切分 cut={cut}', False, 'split_at 返回 None')
            return False

    out.parent.mkdir(parents=True, exist_ok=True)
    if out.exists():
        out.unlink()
    plan = build_sequence_plan(converter, sequence.clips, str(out), model,
                               quality=23, use_gpu=False)
    label = f'cut={cut}' if cut is not None else '整段'
    if plan is None:
        check(f'构建导出计划（{label}）', False, 'build_sequence_plan 返回 None')
        return False

    result = _run(plan.cmd)
    if result.returncode != 0:
        check(f'执行导出（{label}）', False,
              (result.stderr or '').strip()[-600:])
        return False

    info = video_info(ffprobe, out)
    frames = int(info.get('nb_read_frames') or 0)
    duration = float(info.get('format_duration') or 0.0)
    ok = check(f'帧数 {expected_frames}（{label}）', frames == expected_frames,
               f'实际 {frames}')
    ok &= check(f'时长 {expected_duration:.3f}s（{label}）',
                abs(duration - expected_duration) < 0.02, f'实际 {duration:.3f}')

    if verify_media:
        bands = band_sequence(decode_rgb_frames(ffmpeg, out))
        expected = EXPECTED_BANDS[:len(bands)]
        mismatches = [index for index, (got, want)
                      in enumerate(zip(bands, expected)) if got != want]
        ok &= check(f'色带顺序与切点一致（{label}）',
                    not mismatches, f'错位帧 {mismatches[:8]}')
        audio = audio_info(ffprobe, out)
        ok &= check(f'保留音轨（{label}）', bool(audio), json.dumps(audio))
        if audio:
            samples = decode_audio_mono(ffmpeg, out)
            bad = []
            for expect_hz, start, size in tone_probe_windows(cut):
                got_hz = tone_frequency(samples, 48000, start, start + size)
                if abs(got_hz - expect_hz) > expect_hz * 0.12:
                    bad.append(f'{expect_hz}→{got_hz:.0f}')
            ok &= check(f'音阶顺序与切点一致（{label}）', not bad, '；'.join(bad))
    return bool(ok)


def run_info_worker_scenario(ffmpeg: str, ffprobe: str, src: Path) -> bool:
    """真实导入路径：InfoWorker 合并 streams 后 has_audio 必须为 True。

    这是「有音轨素材被标静音 → 拆分导出用 anullsrc 覆盖原音轨」的 P1 回归，
    单独走 ``EditPage._import_files`` 才能覆盖（core 层直接造 clip 会带对信息）。
    """
    import time

    from PyQt6.QtWidgets import QApplication

    from core.converter import MediaConverter
    from gui.pages.edit_page import EditPage

    app = QApplication.instance() or QApplication([])
    converter = MediaConverter()
    converter._ffmpeg_mgr.ffmpeg_path = ffmpeg
    converter._ffmpeg_mgr.ffprobe_path = ffprobe
    page = EditPage(converter)
    page._start_timeline_workers = lambda: None
    page._preview_timer.stop()
    page._import_files([str(src)])
    deadline = time.monotonic() + 30.0
    while page._info_worker is not None and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.02)
    app.processEvents()
    ok = bool(page._append_clip(str(src)))
    page._preview_timer.stop()
    page._play_timer.stop()
    clip = page._sequence.clips[0] if page._sequence.clips else None
    has_audio = bool(clip and clip.has_audio)
    codec = clip.audio_codec if clip else ''
    try:
        page.deleteLater()
        app.processEvents()
    except RuntimeError:
        pass
    check('真实导入路径保留 has_audio', ok and has_audio,
          f'append={ok} has_audio={has_audio} codec={codec!r}')
    return ok and has_audio


def parse_args(argv=None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description='真实 FFmpeg 序列 / 拆分导出端到端冒烟')
    parser.add_argument('--video', default='',
                        help='自定义素材（3s、带音轨；默认用 lavfi 生成判据素材）')
    parser.add_argument('--cut', type=float, default=0.8,
                        help='主场景切点（秒，默认 0.8；同时跑非帧对齐的 +0.013）')
    parser.add_argument('--out', default='',
                        help='产物目录（默认 tmp/e2e-data/tmp/e2e-sequence）')
    parser.add_argument('--sweep', action='store_true',
                        help='追加 9 个非帧对齐切点扫描')
    parser.add_argument('--info-worker', dest='info_worker', action='store_true',
                        help='追加真实导入路径（InfoWorker）场景')
    return parser.parse_args(argv)


def main(argv=None) -> int:
    _prepare_stdio()
    args = parse_args(argv)
    print('=' * 70)
    print('真实 FFmpeg 序列 / 拆分导出冒烟')
    print('=' * 70)
    print(f'平台: {pc.current_platform()} | Python: {sys.version.split()[0]}')

    from core.converter import MediaConverter
    from core.edit import EditModel

    converter = MediaConverter()
    if not check('MediaConverter.init() 找到 FFmpeg', converter.init(),
                 str(converter.ffmpeg_path)):
        print('\nFFmpeg 不可用，中止（请先安装 ffmpeg 或设置 FFMPEG_PATH）。')
        return 1
    ffmpeg = str(converter.ffmpeg_path)
    ffprobe = str(converter.ffprobe_path or '')

    out_dir = Path(args.out) if args.out else paths.tmp_dir() / 'e2e-sequence'
    out_dir.mkdir(parents=True, exist_ok=True)

    if args.video:
        src = Path(args.video).expanduser().resolve()
        if not check('自定义素材存在', src.is_file(), str(src)):
            return 1
        verify_media = False
        print('自定义素材：只核验帧数 / 时长（色带 / 音阶判据仅对内置素材有效）')
        summary = converter.get_file_summary(str(src))
        expected_frames = 0
        expected_duration = float(summary.get('duration') or 0.0)
    else:
        src = out_dir / 'src.mp4'
        if not check('生成判据素材', make_test_media(ffmpeg, src), str(src)):
            return 1
        verify_media = True
        expected_frames = SOURCE_FRAMES
        expected_duration = SOURCE_DURATION

    model = EditModel(width=SOURCE_WIDTH, height=SOURCE_HEIGHT, fps=SOURCE_FPS)
    if not verify_media:
        # 自定义素材：不缩放 / 不改帧率，按源输出
        model = EditModel()

    if args.video:
        # 自定义素材的期望帧数 / 时长按源推算
        info = video_info(ffprobe, src)
        expected_frames = int(info.get('nb_read_frames') or 0)
        expected_duration = float(info.get('format_duration')
                                  or expected_duration or 0.0)

    results = []
    for cut in (args.cut, round(args.cut + 0.013, 3)):
        target = out_dir / f'out_cut_{cut:.3f}.mp4'
        ok = export_and_verify(converter, ffmpeg, ffprobe, src, cut, target,
                               model, expected_frames, expected_duration,
                               verify_media)
        results.append(ok)

    if args.sweep:
        for cut in SWEEP_CUTS:
            target = out_dir / f'sweep_cut_{cut:.3f}.mp4'
            ok = export_and_verify(converter, ffmpeg, ffprobe, src, cut,
                                   target, model, expected_frames,
                                   expected_duration, verify_media)
            results.append(ok)

    if args.info_worker:
        results.append(run_info_worker_scenario(ffmpeg, ffprobe, src))

    print('-' * 70)
    print(f'产物目录: {out_dir}')
    if FAILED:
        print(f'失败 {len(FAILED)} 项: ' + '；'.join(FAILED))
        return 1
    print(f'全部通过（{len(results)} 个场景）')
    return 0


if __name__ == '__main__':
    sys.exit(main())
