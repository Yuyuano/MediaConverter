"""剪辑页的后台线程：雪碧图生成、关键帧探测。

两者都是「可选增强」：失败只影响时间轴的观感 / 吸附，不阻塞参数编辑与导出，
所以 ``run()`` 内部把异常收敛成空结果，绝不把异常抛回 Qt。
"""
import logging

from PyQt6.QtCore import QThread, pyqtSignal

from core.sprites import SpriteGenerator, cleanup_sprites

logger = logging.getLogger('MediaConverter')


class SpriteWorker(QThread):
    """生成时间轴雪碧图（可取消）。

    Signals:
        sprites_ready: ``SpriteIndex`` 或 ``None``（失败 / 取消）
    """
    sprites_ready = pyqtSignal(object)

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
            logger.warning("生成时间轴缩略图失败: %s", exc)
        finally:
            self._generator = None

    def cancel(self):
        """请求取消并终止正在运行的 ffmpeg"""
        self.requestInterruption()
        generator = self._generator
        if generator is not None:
            generator.cancel()


class KeyframeWorker(QThread):
    """探测关键帧时间戳（用于手柄吸附 / 流复制校验）。

    Signals:
        keyframes_ready: ``(视频路径, List[float])``
    """
    keyframes_ready = pyqtSignal(str, object)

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
            logger.warning("探测关键帧失败: %s", exc)
