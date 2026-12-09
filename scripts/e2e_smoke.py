#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""真实 FFmpeg 端到端冒烟（发布前手动跑，不进 CI）。

单元测试全部 mock 掉 FFmpeg，只能证明逻辑正确；本脚本用**真实 FFmpeg** 跑通
各条转换链路，证明"装出来的软件在该平台上确实能转"。用于：

* 换 FFmpeg 大版本后的人工回归（例如 NVENC 驱动要求变化、8.x → 9.x）；
* 发版前在 Linux / macOS / Windows 上各跑一次；
* 排查"单测全绿但用户转不出来"的问题。

用法（在工作目录的虚拟环境里跑，需要真实 ``ffmpeg`` / ``ffprobe`` 在 PATH 上）::

    python scripts/e2e_smoke.py

Windows::

    .venv\\Scripts\\python scripts\\e2e_smoke.py

退出码 0 表示全部通过；1 表示有失败项（失败原因逐条打印）。
产物落在程序内的 ``tmp/e2e/``（gitignore 覆盖），不写项目外目录。
"""
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core import paths, platform_compat as pc                # noqa: E402
from core import updater                                     # noqa: E402
from core.converter import MediaConverter                    # noqa: E402
from core.options import ConvertOptions                      # noqa: E402
from core.options_builder import merge_options               # noqa: E402
from core.target_size import target_size_to_bitrate          # noqa: E402

# 冒烟产物与运行期数据全部钉在项目的 tmp/e2e-data 下：否则 concat_videos()
# 会往仓库 history/history.json 写真实记录，污染开发者本机状态。
paths.override_data_root(paths.program_dir() / 'tmp' / 'e2e-data')

#: 失败项名称（供退出码与汇总使用；测试会读写它）
FAILED = []


def _prepare_stdio() -> None:
    """把标准输出/错误切成 UTF-8 且**永不因编码崩溃**。

    Windows 控制台默认是 cp936 / cp1252，打印 GBK 之外的字符（例如 ✓）会抛
    ``UnicodeEncodeError`` 让整个脚本以非 0 退出——冒烟脚本自己崩掉会掩盖真实结果。
    与 ``tui.py:_prepare_stdio()`` 同一思路：只重配置编码，不替换流对象。
    """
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


def _ffmpeg(*args: str) -> subprocess.CompletedProcess:
    """直接调用系统 ffmpeg 准备测试素材（不走被测代码）。"""
    return subprocess.run([pc.FFMPEG_EXE, '-hide_banner', '-loglevel', 'error', *args],
                          capture_output=True, text=True,
                          **pc.no_window_kwargs())


def _make_inputs(out_dir: Path):
    """用 ffmpeg 自己生成测试素材，避免依赖仓库内二进制文件。"""
    out_dir.mkdir(parents=True, exist_ok=True)
    video = out_dir / 'input.mp4'
    video2 = out_dir / 'input2.mp4'
    audio = out_dir / 'input.wav'
    image = out_dir / 'input.png'

    result = _ffmpeg('-y', '-f', 'lavfi',
                     '-i', 'testsrc=size=640x480:rate=30:duration=2',
                     '-f', 'lavfi', '-i', 'sine=frequency=440:duration=2',
                     '-c:v', 'libx264', '-pix_fmt', 'yuv420p', '-c:a', 'aac',
                     '-shortest', str(video))
    check('生成测试视频 (libx264)', result.returncode == 0, result.stderr.strip()[:200])

    result = _ffmpeg('-y', '-f', 'lavfi',
                     '-i', 'testsrc=size=320x240:rate=25:duration=1',
                     '-c:v', 'libx264', '-pix_fmt', 'yuv420p', str(video2))
    check('生成第二段测试视频（拼接用）', result.returncode == 0, result.stderr.strip()[:200])

    result = _ffmpeg('-y', '-f', 'lavfi', '-i', 'sine=frequency=440:duration=1', str(audio))
    check('生成测试音频', result.returncode == 0, result.stderr.strip()[:200])

    result = _ffmpeg('-y', '-f', 'lavfi', '-i', 'testsrc=size=800x600:rate=1',
                     '-frames:v', '1', str(image))
    check('生成测试图片', result.returncode == 0, result.stderr.strip()[:200])
    return video, video2, audio, image


def _convert(converter: MediaConverter, src: Path, dst: Path,
             fmt: str, media_type: str, override: ConvertOptions = None) -> bool:
    """用 core 的格式基线 + options_builder 合并出参数并真实转换。"""
    opts = merge_options(converter.get_default_opts(fmt, media_type),
                         override or ConvertOptions())
    return converter.convert(str(src), str(dst), opts, add_to_history=False)


def main() -> int:
    _prepare_stdio()
    print('=' * 70)
    print('真实 FFmpeg 端到端冒烟')
    print('=' * 70)
    print(f'平台: {pc.current_platform()} | Python: {sys.version.split()[0]}')

    converter = MediaConverter()
    if not check('MediaConverter.init() 找到 FFmpeg', converter.init(),
                 str(converter.ffmpeg_path)):
        print('\nFFmpeg 不可用，中止（请先安装 ffmpeg 或设置 FFMPEG_PATH）。')
        return 1

    out_dir = paths.tmp_dir() / 'e2e'
    video, video2, audio, image = _make_inputs(out_dir)

    # ── 1. 视频 → mp4（格式基线 quality=23 / preset=medium）──
    out_mp4 = out_dir / 'out.mp4'
    check('视频 → mp4 转换', _convert(converter, video, out_mp4, 'mp4', 'video'),
          f'{out_mp4.stat().st_size if out_mp4.exists() else 0} B')

    # ── 2. 视频 → gif（基线 480 宽 / 15fps，v5.6.3 起单文件页也生效）──
    out_gif = out_dir / 'out.gif'
    ok = _convert(converter, video, out_gif, 'gif', 'video')
    check('视频 → gif 转换', ok)
    info = converter.get_info(str(out_gif)) if ok and out_gif.exists() else {}
    try:
        width = int(info.get('width'))
    except (TypeError, ValueError):
        width = None
    fps_raw = info.get('fps') or info.get('r_frame_rate') or ''
    check('GIF 基线宽 480 生效', width == 480, f'实际 width={width}')
    check('GIF 基线 15fps 生效', str(fps_raw).startswith('15'), f'实际 fps={fps_raw}')

    # ── 3. 音频 → mp3（基线 codec=libmp3lame / 192k）──
    out_mp3 = out_dir / 'out.mp3'
    audio_opts = merge_options(converter.get_default_opts('mp3', 'audio'), ConvertOptions())
    check('音频 → mp3 转换',
          converter.convert(str(audio), str(out_mp3), audio_opts, add_to_history=False),
          f'codec={audio_opts.audio_codec} bitrate={audio_opts.audio_bitrate}')

    # ── 4. 图片 → jpg（滑块质量 85）──
    out_jpg = out_dir / 'out.jpg'
    check('图片 → jpg 转换',
          _convert(converter, image, out_jpg, 'jpg', 'image', ConvertOptions(quality=85)),
          f'{out_jpg.stat().st_size if out_jpg.exists() else 0} B')

    # ── 5. 视频拼接（concat demuxer + 流复制）──
    out_concat = out_dir / 'concat.mp4'
    check('视频拼接（concat + 流复制）',
          converter.concat_videos([str(video), str(video2)], str(out_concat), stream_copy=True),
          f'{out_concat.stat().st_size if out_concat.exists() else 0} B')

    # ── 6. 智能压缩反推码率 ──
    duration = converter.get_duration(str(video))
    kbps = target_size_to_bitrate(duration, 1.0)
    check('智能压缩反推码率', kbps > 0,
          f'duration={duration:.2f}s target=1MB -> {kbps}kbps')

    # ── 7. 更新包 SHA256 校验（真实文件哈希 + SHA256SUMS 解析 + 篡改检测）──
    if out_mp4.exists():
        digest = updater.file_sha256(out_mp4)
        sums_file = out_dir / 'SHA256SUMS.txt'
        sums_file.write_text(f'{digest}  {out_mp4.name}\n', encoding='utf-8')
        table = updater.parse_sums(sums_file.read_text(encoding='utf-8'))
        check('SHA256SUMS 解析与本地文件一致',
              table.get(out_mp4.name.lower()) == digest, f'{digest[:16]}…')
        tampered = out_dir / 'tampered.mp4'
        tampered.write_bytes(out_mp4.read_bytes() + b'x')
        check('篡改后的文件哈希不同（校验能抓到）',
              updater.file_sha256(tampered) != digest)

    # ── 8. 命令构建（能落到真实 FFmpeg 参数）──
    cmd = converter.build_command(str(video), str(out_dir / 'preview.mp4'),
                                  converter.get_default_opts('gif', 'video'))
    check('命令构建可用', isinstance(cmd, list) and len(cmd) > 3,
          ' '.join(cmd[:6]) + ' …')

    print('\n' + '=' * 70)
    if FAILED:
        print(f'失败 {len(FAILED)} 项: ' + ', '.join(FAILED))
        return 1
    # 收尾这行在 Windows GBK 控制台打印非 GBK 字符会抛 UnicodeEncodeError，
    # 所以只用 ASCII 的 OK 标记（真正的保险是 _prepare_stdio 里的 errors='replace'）。
    print(f'全部通过 [OK]（产物目录: {out_dir}）')
    return 0


if __name__ == '__main__':
    sys.exit(main())
