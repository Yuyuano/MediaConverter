#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""libmpv 真实播放冒烟（可选，不阻塞常规 CI）。

为什么单独一个脚本
------------------
``python-mpv`` 在 **import 期**加载 libmpv，缺运行库直接抛 ``OSError``；
常规单测因此全部走「降级路径」（注入假 player）。本脚本在**子进程**里
把 ``MC_MPV_LIB_DIR``（或 ``--lib-dir``）临时加入进程 PATH 后再 import，
从而用真实 libmpv 验证：打开文件、读时长、设 vf、精确 seek、逐帧、
ab-loop 与关闭。PATH 只在当前子进程内生效，不触及系统环境。

用法::

    # 只检查运行库是否可用（无则输出 SKIP 并返回 0）
    python scripts/mpv_smoke.py --check

    # 完整冒烟（自动用项目 FFmpeg 生成 3s 测试视频）
    python scripts/mpv_smoke.py --lib-dir libmpv

    # 指定视频 / FFmpeg
    python scripts/mpv_smoke.py --lib-dir libmpv --video tmp/smoke.mp4 \
        --ffmpeg ffmpeg/ffmpeg.exe

退出码：0 = PASS 或 SKIP（无运行库，属预期降级）；1 = 真实失败。
"""
import argparse
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _prepare_lib_dir(lib_dir: str) -> None:
    """把 libmpv 所在目录加入**本进程** PATH（仅子进程生命周期内）"""
    if not lib_dir:
        return
    path = Path(lib_dir).resolve()
    if not path.is_dir():
        print(f'[!] libmpv 目录不存在: {path}')
        return
    os.environ['PATH'] = str(path) + os.pathsep + os.environ.get('PATH', '')
    print(f'[*] 预览运行库目录: {path}')


def _import_mpv():
    try:
        import mpv    # noqa: F401
    except (ImportError, OSError, RuntimeError) as exc:
        print(f'SKIP: libmpv 不可用（{type(exc).__name__}: {exc}）')
        print('      这是预期的降级路径：剪辑页仍可编辑参数与导出。')
        return None
    return mpv


def _make_video(ffmpeg: str, target: Path) -> bool:
    if not ffmpeg:
        ffmpeg = 'ffmpeg'
    command = [ffmpeg, '-hide_banner', '-loglevel', 'error', '-y',
               '-f', 'lavfi', '-i', 'testsrc2=size=320x240:rate=30:duration=3',
               '-c:v', 'libx264', '-pix_fmt', 'yuv420p', str(target)]
    try:
        result = subprocess.run(command, capture_output=True, text=True,
                                timeout=120)
    except (OSError, subprocess.SubprocessError) as exc:
        print(f'[!] 生成测试视频失败: {exc}')
        return False
    if result.returncode != 0:
        print(f'[!] 生成测试视频失败: {(result.stderr or "")[-300:]}')
        return False
    return True


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description='libmpv 真实播放冒烟')
    parser.add_argument('--check', action='store_true',
                        help='只检查运行库可用性（无则 SKIP 返回 0）')
    parser.add_argument('--lib-dir', default=os.environ.get('MC_MPV_LIB_DIR', ''),
                        help='libmpv 所在目录（默认读环境变量 MC_MPV_LIB_DIR）')
    parser.add_argument('--video', default='',
                        help='测试视频路径（缺省自动生成 3s 视频）')
    parser.add_argument('--ffmpeg',
                        default=str(ROOT / 'ffmpeg' / 'ffmpeg.exe')
                        if os.name == 'nt' else str(ROOT / 'ffmpeg' / 'ffmpeg'),
                        help='用于生成测试视频的 ffmpeg')
    args = parser.parse_args(argv)

    sys.path.insert(0, str(ROOT))
    _prepare_lib_dir(args.lib_dir)
    mpv = _import_mpv()
    if mpv is None:
        return 0
    if args.check:
        print(f'PASS: libmpv 可用（mpv {getattr(mpv, "MPV_VERSION", "?")}）')
        return 0

    from core.edit import EditModel
    from core.preview_pipeline import PreviewPipeline

    tmp = None
    if args.video:
        video = Path(args.video)
    else:
        tmp = tempfile.TemporaryDirectory(prefix='mediaconverter-mpv-')
        video = Path(tmp.name) / 'smoke.mp4'
        if not _make_video(args.ffmpeg, video):
            return 1

    player = None
    try:
        player = mpv.MPV(vo='null', audio='no')
        pipeline = PreviewPipeline(player)
        if not pipeline.open(str(video)):
            print('FAIL: 打开视频失败')
            return 1
        waited = 0.0
        while pipeline.duration <= 0 and waited < 10.0:
            time.sleep(0.05)
            waited += 0.05
        duration = pipeline.duration
        if duration <= 0:
            print('FAIL: 读不到视频时长')
            return 1
        pipeline.set_paused(True)
        model = EditModel(crop_w=160, crop_h=120, rotate=90, flip_h=True)
        if not pipeline.apply_model(model):
            print('FAIL: 应用预览滤镜失败')
            return 1
        if 'transpose' not in str(pipeline.player.vf):
            print('FAIL: mpv vf 未包含 transpose')
            return 1
        if not pipeline.seek(1.5, exact=True):
            print('FAIL: 精确 seek 失败')
            return 1
        time.sleep(0.2)
        position = pipeline.time_pos
        if abs(position - 1.5) > 0.2:
            print(f'FAIL: seek 后时间位置异常 {position}')
            return 1
        pipeline.frame_step(1)
        time.sleep(0.1)
        if not pipeline.set_ab_loop(0.5, 2.0):
            print('FAIL: 设置 ab-loop 失败')
            return 1
        pipeline.clear_ab_loop()
        pipeline.close()
        print(f'PASS: libmpv 播放/滤镜/seek/逐帧/ab-loop 全通过'
              f'（时长 {duration:.2f}s，seek 后 {position:.2f}s）')
        return 0
    except (OSError, RuntimeError, ValueError, AttributeError) as exc:
        print(f'FAIL: {type(exc).__name__}: {exc}')
        return 1
    finally:
        try:
            if player is not None and getattr(player, 'handle', None):
                player.terminate()
        except (OSError, RuntimeError, ValueError, AttributeError):
            pass
        if tmp is not None:
            tmp.cleanup()


if __name__ == '__main__':
    sys.exit(main())