"""剪辑页的后台线程：雪碧图生成、关键帧探测。

两者都是「可选增强」：失败只影响时间轴的观感 / 吸附，不阻塞参数编辑与导出，
所以 ``run()`` 内部把异常收敛成空结果，绝不把异常抛回 Qt。
"""
import logging
import os
import subprocess
import tempfile
from pathlib import Path

from PyQt6.QtCore import QThread, pyqtSignal

from core import platform_compat as pc
from core.paths import tmp_dir
from core.sprites import SpriteGenerator, cleanup_sprites

logger = logging.getLogger('MediaConverter')


class SpriteWorker(QThread):
    """生成时间轴雪碧图（可取消）。

    Signals:
        sprites_ready: ``SpriteIndex`` 或 ``None``（失败 / 取消）
    """
    sprites_ready = pyqtSignal(object)
    failed = pyqtSignal(str, str)

    def __init__(self, converter, video: str, duration: float = 0.0):
        super().__init__()
        self.converter = converter
        self.video = video
        self.duration = duration
        self._generator = None

    def run(self):
        try:
            if self.isInterruptionRequested():
                return
            provider = getattr(self.converter, 'get_keyframes', None)
            self._generator = SpriteGenerator(
                getattr(self.converter, 'ffmpeg_path', None),
                getattr(self.converter, 'ffprobe_path', None),
                process_start=getattr(self.converter, 'register_process', None),
                process_end=getattr(self.converter, 'unregister_process', None),
                # 与 KeyframeWorker 共用 MediaProbe 的关键帧缓存，省一次 ffprobe
                keyframe_provider=provider if callable(provider) else None,
            )
            index = self._generator.generate(self.video, self.duration)
            if self.isInterruptionRequested() or index is None:
                if index is not None:
                    cleanup_sprites(index.root)
                return
            self.sprites_ready.emit(index)
        except (OSError, ValueError, RuntimeError) as exc:
            logger.exception("生成时间轴缩略图失败: %s", exc)
            self.failed.emit(self.video, str(exc))
        except Exception as exc:  # noqa: BLE001 - QThread.run 里逃出的异常会让进程 abort
            logger.exception("生成时间轴缩略图异常: %s", exc)
            self.failed.emit(self.video, str(exc))
        finally:
            self._generator = None

    def cancel(self):
        """请求取消并终止正在运行的 ffmpeg"""
        self.requestInterruption()
        generator = self._generator
        if generator is not None:
            generator.cancel()
        # 关键帧快路径的 ffprobe 走 converter 探测实例，generator.cancel
        # 管不到它；不联动终止的话退出时线程会卡在 communicate 导致崩溃
        cancel_probes = getattr(self.converter, 'cancel_probes', None)
        if callable(cancel_probes):
            cancel_probes()


class FrameGrabWorker(QThread):
    """框选裁剪覆盖层：截取源视频当前帧（PNG，只落 ``tmp/crop/``）。

    Signals:
        frame_ready: ``(source, png 路径)``；失败 / 取消 / 缺 FFmpeg 路径为空串
    """
    frame_ready = pyqtSignal(str, str)

    def __init__(self, converter, video: str, position: float = 0.0):
        super().__init__()
        self.converter = converter
        self.video = video
        self.position = float(position or 0.0)
        self._process = None
        self._out_dir = None

    def set_output_dir(self, directory):
        """把截帧输出落到指定子目录（裁剪对话框用独立子目录，关闭时整目录清理）。"""
        self._out_dir = Path(directory) if directory else None

    def run(self):
        out = None
        try:
            if self.isInterruptionRequested():
                self.frame_ready.emit(self.video, '')
                return
            ffmpeg = getattr(self.converter, 'ffmpeg_path', None)
            if not ffmpeg:
                self.frame_ready.emit(self.video, '')
                return
            out_dir = self._out_dir or (tmp_dir() / 'crop')
            out_dir.mkdir(parents=True, exist_ok=True)
            # 唯一文件名：剪辑页框选与转换页裁剪对话框可能同时截帧（旧实现共用
            # 固定 frame.png 会互相覆盖）；调用方加载后负责删除。
            fd, temp_name = tempfile.mkstemp(
                prefix='frame_', suffix='.png', dir=str(out_dir))
            try:
                os.close(fd)
            except OSError:
                pass
            out = Path(temp_name)
            cmd = [ffmpeg, '-hide_banner', '-loglevel', 'error', '-y',
                   '-ss', f'{max(0.0, self.position):.3f}',
                   '-i', self.video, '-frames:v', '1', str(out)]
            process = subprocess.Popen(
                cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                text=True, encoding='utf-8', errors='replace',
                **pc.no_window_kwargs())
            self._process = process
            register = getattr(self.converter, 'register_process', None)
            if callable(register):
                register(process)
            try:
                _stdout, stderr = process.communicate(timeout=20)
            except subprocess.TimeoutExpired:
                process.kill()
                process.communicate()
                logger.warning("框选截帧超时: %s", self.video)
                self._remove(out)
                self.frame_ready.emit(self.video, '')
                return
            finally:
                unregister = getattr(self.converter, 'unregister_process', None)
                if callable(unregister):
                    unregister(process)
                self._process = None
            if process.returncode == 0 and out.is_file():
                self.frame_ready.emit(self.video, str(out))
            else:
                logger.warning("框选截帧失败（退出码 %s）: %s",
                               process.returncode, (stderr or '').strip()[-300:])
                self._remove(out)
                self.frame_ready.emit(self.video, '')
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
            logger.exception("框选截帧异常: %s", exc)
            self._remove(out)
            self.frame_ready.emit(self.video, '')
        except Exception as exc:  # noqa: BLE001 - QThread.run 里逃出的异常会让进程 abort
            logger.exception("框选截帧未预期异常: %s", exc)
            self._remove(out)
            self.frame_ready.emit(self.video, '')

    @staticmethod
    def _remove(path):
        if path is None:
            return
        try:
            Path(path).unlink(missing_ok=True)
        except OSError:
            pass

    def cancel(self):
        """请求取消并终止正在运行的 ffmpeg"""
        self.requestInterruption()
        process = self._process
        if process is not None and process.poll() is None:
            try:
                process.terminate()
            except OSError:
                pass


class KeyframeWorker(QThread):
    """探测关键帧时间戳（用于手柄吸附 / 流复制校验）。

    Signals:
        keyframes_ready: ``(视频路径, List[float])``
    """
    keyframes_ready = pyqtSignal(str, object)
    failed = pyqtSignal(str, str)

    def __init__(self, converter, video: str):
        super().__init__()
        self.converter = converter
        self.video = video

    def run(self):
        try:
            if self.isInterruptionRequested():
                return
            getter = getattr(self.converter, 'get_keyframes', None)
            frames = getter(self.video) if callable(getter) else []
            if self.isInterruptionRequested():
                return
            self.keyframes_ready.emit(self.video, list(frames or []))
        except (OSError, ValueError, RuntimeError) as exc:
            logger.exception("探测关键帧失败（%s）: %s", self.video, exc)
            self.failed.emit(self.video, str(exc))
            if not self.isInterruptionRequested():
                self.keyframes_ready.emit(self.video, [])
        except Exception as exc:  # noqa: BLE001 - QThread.run 里逃出的异常会让进程 abort
            logger.exception("探测关键帧异常（%s）: %s", self.video, exc)
            self.failed.emit(self.video, str(exc))
            if not self.isInterruptionRequested():
                self.keyframes_ready.emit(self.video, [])

    def cancel(self):
        """请求取消并终止正在运行的 ffprobe"""
        self.requestInterruption()
        cancel_probes = getattr(self.converter, 'cancel_probes', None)
        if callable(cancel_probes):
            cancel_probes()
