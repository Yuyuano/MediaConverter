"""剪辑页的职责拆分：预览代理控制器 / 框选裁剪控制器（P2 GUI #18）。

``EditPage`` 保留页面装配、序列编辑、导出与播放编排；这两块相对独立的状态机
拆到本模块：

* :class:`PreviewProxyController`：720p 预览代理的生成 / 进度 / 就绪 / 失败 /
  切源 / 缓存策略（对应 ``_proxy_paths`` / ``_proxy_workers`` / ``_proxy_progress``
  / ``_proxy_failures`` / ``_proxy_sizes`` 五个状态字典）。
* :class:`CropModeController`：交互式框选裁剪的进入 / 截帧 / 数值同步 / 应用 /
  取消 / 退出（对应 ``_crop_mode`` / ``_crop_entry`` / ``_crop_apply`` /
  ``_crop_worker``）。

两个控制器只通过 ``page`` 引用调用页面已有能力（切预览源、预览比例、状态栏、
序列模型、``_stop_worker`` 等）；``EditPage`` 上保留同名属性与方法代理
（property + 转发方法），旧代码与 ``tests/test_gui_edit_page.py`` 无需改动。
"""
from __future__ import annotations

import logging
import os
from dataclasses import replace as dataclass_replace
from pathlib import Path

from PyQt6.QtGui import QPixmap
from PyQt6.QtWidgets import QMessageBox

from core import preview_quality
from core import proxy as proxy_core
from core import proxy_cache
from core.edit import format_timecode
from core.paths import is_within_directory, tmp_dir
from gui.workers.edit_workers import FrameGrabWorker
from gui.workers.proxy_worker import ProxyWorker

logger = logging.getLogger('MediaConverter')


class PreviewProxyController:
    """720p 预览代理状态机（智能画质档）。"""

    def __init__(self, page):
        self.page = page
        self.paths = {}
        self.workers = {}
        self.progress = {}
        self.failures = {}
        self.sizes = {}

    # ── 判定 / 坐标 ──────────────────────────────────────
    def bitrate(self, source: str) -> int:
        """源视频码率（bps）；探测信息里没有时返回 0（智能判定按分辨率）。"""
        info = self.page._pool_info.get(source) or {}
        for key in ('bitrate', 'bit_rate'):
            try:
                value = int(float(info.get(key) or 0))
            except (TypeError, ValueError):
                value = 0
            if value > 0:
                return value
        return 0

    def clip_needs_proxy(self, clip) -> bool:
        """当前画质档 + 素材尺寸/码率是否应该生成 720p 代理。"""
        page = self.page
        if (clip is None
                or page._preview_quality != preview_quality.QUALITY_SMART
                or self.failures.get(clip.source)):
            return False
        try:
            width = int(getattr(clip, 'width', 0) or 0)
            height = int(getattr(clip, 'height', 0) or 0)
        except (TypeError, ValueError):
            width = height = 0
        if width <= 0 or height <= 0:
            info = page._pool_info.get(clip.source) or {}
            try:
                width = int(info.get('width') or 0)
                height = int(info.get('height') or 0)
            except (TypeError, ValueError):
                width = height = 0
        if width <= 0 or height <= 0:
            return False
        return proxy_core.smart_needs_proxy(width, height, self.bitrate(clip.source))

    @staticmethod
    def display_size(clip) -> tuple:
        try:
            return proxy_core.target_size(int(clip.width or 0),
                                          int(clip.height or 0))
        except (TypeError, ValueError):
            return (0, 0)

    def preview_source_for(self, clip) -> str:
        """当前选段在预览层实际应加载的源（代理就绪时用代理，否则原片）。"""
        if clip is None:
            return ''
        if self.page._preview_quality == preview_quality.QUALITY_SMART:
            proxy = self.paths.get(clip.source)
            if proxy and Path(proxy).is_file():
                return proxy
        return clip.source

    def effective_quality(self) -> str:
        """传给 mpv 的渲染档位；智能档统一按流畅渲染（代理/实时降采样）。"""
        if self.page._preview_quality == preview_quality.QUALITY_SMART:
            return preview_quality.QUALITY_SMOOTH
        return self.page._preview_quality

    def preview_model_for_source(self, clip, source: str):
        """把源像素裁剪框映射到 720p 代理坐标系。

        代理只用于预览，但裁剪参数仍按源分辨率保存（导出以源为准）；直接拿
        源 crop 值套到 720p 代理上会裁错位置，因此这里按比例换算。
        """
        page = self.page
        model = page._model
        if clip is None or not source:
            return model
        proxy = self.paths.get(clip.source)
        if not proxy or os.path.normcase(os.path.abspath(source)) != \
                os.path.normcase(os.path.abspath(proxy)):
            return model
        crop = model.crop()
        if crop is None:
            return model
        src_w = int(getattr(clip, 'width', 0) or 0)
        src_h = int(getattr(clip, 'height', 0) or 0)
        proxy_w, proxy_h = self.sizes.get(clip.source) or \
            self.display_size(clip)
        if src_w <= 0 or src_h <= 0 or proxy_w <= 0 or proxy_h <= 0:
            return model
        scale_x = proxy_w / float(src_w)
        scale_y = proxy_h / float(src_h)
        crop_w, crop_h, crop_x, crop_y = crop
        return dataclass_replace(
            model,
            crop_w=max(2, int(round(crop_w * scale_x))),
            crop_h=max(2, int(round(crop_h * scale_y))),
            crop_x=max(0, int(round(crop_x * scale_x))),
            crop_y=max(0, int(round(crop_y * scale_y))),
        )

    # ── 生成 ────────────────────────────────────────────
    def ensure_for_clip(self, clip):
        """按需为当前段启动后台 720p 代理生成（去重 / 缓存命中直接登记）。"""
        page = self.page
        if not self.clip_needs_proxy(clip):
            return
        source = clip.source
        if source in self.paths or source in self.workers:
            return
        if page._proxy_cache_mode == 'lru' and proxy_cache.is_cached(source):
            path = proxy_cache.proxy_path(source)
            self.paths[source] = str(path)
            self.sizes[source] = self.display_size(clip)
            proxy_cache.touch(path)
            self.update_indicator()
            if page._current_clip() is not None and \
                    page._current_clip().source == source:
                self.schedule_switch(source)
            return
        output = str(proxy_cache.proxy_path(source))
        try:
            worker = ProxyWorker(
                page._converter, source, output,
                duration=float(getattr(clip, 'duration', 0.0) or 0.0),
                source_width=int(getattr(clip, 'width', 0) or 0),
                source_height=int(getattr(clip, 'height', 0) or 0),
                has_audio=bool(getattr(clip, 'has_audio', True)))
        except (OSError, ValueError) as exc:
            logger.warning("创建预览代理 worker 失败（%s）: %s", source, exc)
            # 记录失败原因避免每次切段重试，并让用户知道已回退原片
            self.failures[source] = '无法创建代理任务'
            page.status_message.emit(
                f"预览代理创建失败，继续使用原片：{Path(source).name}")
            self.update_indicator()
            return
        self.workers[source] = worker
        self.progress[source] = -1
        worker.progress.connect(
            lambda pct, origin=source: self.on_progress(origin, pct))
        worker.ready.connect(self.on_ready)
        worker.failed.connect(self.on_failed)
        worker.finished.connect(
            lambda origin=source: self.on_worker_finished(origin))
        worker.start()
        page.status_message.emit(
            f"正在后台生成 720p 预览代理（当前已实时降到 720p 播放）："
            f"{Path(source).name}")
        self.update_indicator()

    def on_progress(self, source: str, pct: int):
        try:
            self.progress[source] = int(pct)
        except (TypeError, ValueError):
            self.progress[source] = -1
        clip = self.page._current_clip()
        if clip is not None and clip.source == source:
            self.update_indicator()

    def on_worker_finished(self, source: str):
        """原生 finished 到达：从登记表移除并 deleteLater（成功 / 失败 / 取消共用）。

        ``on_ready`` / ``on_failed`` 不 pop worker，否则这里取不到引用，
        QThread 对象永远不会被释放（P2 GUI #8）。
        """
        worker = self.workers.pop(source, None)
        if worker is not None:
            worker.deleteLater()

    def on_ready(self, source: str, proxy: str):
        page = self.page
        self.progress.pop(source, None)
        if not proxy or not Path(proxy).is_file() or Path(proxy).stat().st_size <= 0:
            self.on_failed(source, "代理文件为空")
            return
        clip = None
        for item in page._sequence.clips:
            if item.source == source:
                clip = item
                break
        if clip is None:
            # 源已从序列移除：不登记代理；不缓存模式下顺手删掉临时文件，
            # LRU 模式保留给下次重新加入时命中缓存。
            logger.warning("代理就绪但源已不在序列中: %s", source)
            if page._proxy_cache_mode == 'off':
                proxy_cache.remove(source)
            self.update_indicator()
            return
        self.paths[source] = proxy
        self.sizes[source] = self.display_size(clip)
        proxy_cache.touch(proxy)
        if page._proxy_cache_mode == 'lru':
            proxy_cache.prune_lru()
        page.status_message.emit(
            f"720p 预览代理已就绪：{Path(source).name}")
        current = page._current_clip()
        if current is not None and current.source == source:
            self.schedule_switch(source)
        self.update_indicator()

    def on_failed(self, source: str, reason: str):
        page = self.page
        self.progress.pop(source, None)
        self.failures[source] = reason or '未知原因'
        page.status_message.emit(
            f"预览代理生成失败（已回退流畅档）：{Path(source).name} — "
            f"{self.failures[source]}")
        self.update_indicator()

    # ── 切源 ────────────────────────────────────────────
    def schedule_switch(self, source: str) -> bool:
        """代理生成完成 → 立即异步切到代理源（播放中也不等暂停）。"""
        page = self.page
        clip = page._current_clip()
        if clip is None or clip.source != source:
            return False
        proxy = self.paths.get(source)
        if not proxy or not Path(proxy).is_file():
            return False
        if page._pipeline is None or page._pipeline.closed:
            return False
        if page._pipeline_source == proxy:
            return True
        return self.switch_to_proxy(source, proxy)

    def switch_to_proxy(self, source: str, proxy: str) -> bool:
        page = self.page
        clip = page._current_clip()
        if (clip is None or clip.source != source
                or page._pipeline is None or page._pipeline.closed):
            return False
        was_playing = not page._pipeline.paused
        try:
            position = min(max(0.0, float(page._pipeline.time_pos or 0.0)),
                           clip.span)
        except (TypeError, ValueError):
            position = 0.0
        if not page._pipeline.open(proxy):
            self.failures[source] = "代理文件无法加载"
            page.status_message.emit("预览代理加载失败，继续使用原片")
            page._open_pipeline_source(clip.source)
            if was_playing:
                page._pipeline.set_paused(False)
                page._play_timer.start()
            return False
        page._pipeline_source = proxy
        page._pipeline.set_paused(True)
        quality = self.effective_quality()
        page._pipeline.apply_quality(quality)
        preview_model = self.preview_model_for_source(clip, proxy)
        page._pipeline.apply_model(
            preview_model,
            max(320, page.preview_surface.width()),
            max(180, page.preview_surface.height()),
            quality=quality)
        page._pipeline.set_ab_loop(page._model.start,
                                   page._model.end
                                   if page._model.end is not None
                                   else clip.duration)
        page._pipeline.seek(position, exact=True)
        if was_playing:
            # 切换源不打断播放：保留原播放状态与进度，继续用代理播
            page._pipeline.set_paused(False)
            page._play_timer.start()
            page.btn_play.setText("暂停")
        else:
            page._pipeline.set_paused(True)
            page._play_timer.stop()
            page.btn_play.setText("播放")
        offset = page._clip_offset(max(0, page._selected))
        page.timeline.set_playhead(offset + position)
        page.label_time.setText(format_timecode(offset + position))
        # 切到代理 = 换了一个 mpv 源：重新建立段尾判定基准
        page._last_play_pos = None
        page._play_armed = not was_playing
        page.status_message.emit("已切换到 720p 预览代理（导出仍用原片）")
        self.update_indicator()
        return True

    # ── 生命周期 / 策略 ─────────────────────────────────
    def cancel_workers(self):
        """取消所有后台代理生成（切档 / 清空序列 / 页面关闭时）。"""
        workers = list(self.workers.values())
        self.workers.clear()
        for worker in workers:
            try:
                cancel = getattr(worker, 'cancel', None)
                if callable(cancel):
                    cancel()
            except RuntimeError:
                pass
            # 统一走 registry：成功 wait 后 deleteLater；超时挂 pending 等
            # 原生 finished（绝不 deleteLater 运行中的 QThread）。
            self.page._stop_worker(worker, wait_ms=2000)
        self.progress.clear()
        self.update_indicator()

    def apply_quality(self):
        """设置页切换画质档后：应用 mpv 渲染档位并调整代理生成。"""
        page = self.page
        if page._preview_quality == preview_quality.QUALITY_SMART:
            for clip in page._sequence.clips:
                self.ensure_for_clip(clip)
        else:
            self.cancel_workers()
        if page._pipeline is not None:
            page._pipeline.apply_quality(self.effective_quality())
        page._schedule_preview()
        self.update_indicator()

    def apply_cache_mode(self):
        """应用代理缓存策略：off 清空并回退原片；lru 只做容量裁剪。"""
        page = self.page
        clip = page._current_clip()
        if page._proxy_cache_mode == 'off':
            self.cancel_workers()
            self.paths.clear()
            self.sizes.clear()
            self.progress.clear()
            if (clip is not None and page._pipeline_source
                    and os.path.normcase(os.path.abspath(page._pipeline_source))
                    != os.path.normcase(os.path.abspath(clip.source))):
                page._open_pipeline_source(clip.source)
            proxy_cache.clear()
        else:
            proxy_cache.prune_lru()
        self.update_indicator()

    def update_indicator(self):
        """预览卡底部代理进度条 / 状态文案（只显示当前选段）。"""
        page = self.page
        row = getattr(page, 'proxy_row', None)
        if row is None:
            return
        clip = page._current_clip()
        source = clip.source if clip is not None else ''
        pct = self.progress.get(source) if source else None
        if pct is not None and source in self.workers:
            page.proxy_row.setVisible(True)
            if pct < 0:
                page.proxy_bar.setRange(0, 0)
                page.proxy_label.setText(
                    f"正在后台生成 720p 预览代理：{Path(source).name}")
            else:
                page.proxy_bar.setRange(0, 100)
                page.proxy_bar.setValue(min(100, max(0, int(pct))))
                page.proxy_label.setText(f"正在生成 720p 预览代理：{pct}%")
        else:
            page.proxy_row.setVisible(False)

class CropModeController:
    """交互式框选裁剪状态机：进入 / 截帧 / 数值同步 / 应用 / 取消 / 退出。"""

    def __init__(self, page):
        self.page = page
        self.mode = False
        self.entry = None
        self.apply = False
        self.worker = None

    def on_mode_toggled(self, checked: bool):
        """进入：暂停播放 + 截源帧替换预览；退出：应用保留 / 取消恢复快照"""
        page = self.page
        if checked:
            if not page._media_path or page._duration <= 0:
                QMessageBox.warning(page, "提示", "请先打开视频再使用框选裁剪")
                page.btn_crop_box.blockSignals(True)
                page.btn_crop_box.setChecked(False)
                page.btn_crop_box.blockSignals(False)
                return
            self.entry = (page.spin_crop_x.value(),
                          page.spin_crop_y.value(),
                          page.spin_crop_w.value(),
                          page.spin_crop_h.value())
            self.apply = False
            self.mode = True
            if page._pipeline is not None and not page._pipeline.closed:
                page._pipeline.set_paused(True)
                page._play_timer.stop()
                page.btn_play.setText("播放")
            position = (page._pipeline.time_pos
                        if page._pipeline is not None
                        and not page._pipeline.closed
                        else page._model.start)
            page.crop_overlay.set_busy("正在截取当前画面…")
            page.preview_stack.setCurrentWidget(page.crop_overlay)
            worker = FrameGrabWorker(page._converter, page._media_path,
                                     position)
            worker.frame_ready.connect(self.on_frame_ready)
            worker.finished.connect(worker.deleteLater)
            worker.finished.connect(
                lambda w=worker: self.forget_worker(w))
            self.worker = worker
            worker.start()
            return
        self.mode = False
        worker = self.worker
        self.worker = None
        if worker is not None:
            try:
                worker.cancel()
            except RuntimeError:
                pass  # worker 已 finished 并被 deleteLater，C++ 对象已销毁
            # 取消后仍有界等待：超时由 _stop_worker 挂到 _pending_workers，保证
            # cleanup / 关窗时看得到它（P2 GUI #9）。
            page._stop_worker(worker, wait_ms=2000)
        if not self.apply and self.entry is not None:
            x, y, w, h = self.entry
            for spin, value in ((page.spin_crop_x, x), (page.spin_crop_y, y),
                                (page.spin_crop_w, w), (page.spin_crop_h, h)):
                spin.blockSignals(True)
                spin.setValue(value)
                spin.blockSignals(False)
            page._on_picture_changed()
        self.entry = None
        if page._pipeline is not None and not page._pipeline.closed:
            page.preview_stack.setCurrentWidget(page.preview_stage)
            page._apply_preview(force=True)
        else:
            page.preview_stack.setCurrentWidget(page.preview_placeholder)
        page._update_preview_aspect()

    def on_frame_ready(self, source: str, path: str):
        page = self.page
        try:
            if not self.mode or source != page._media_path:
                return
            pixmap = QPixmap(path) if path else QPixmap()
            if pixmap.isNull():
                page.status_message.emit("截取当前画面失败，框选裁剪不可用")
                self.exit(apply=False)
                return
            crop = page._model.crop()
            box = (crop[2], crop[3], crop[0], crop[1]) if crop else None
            page.crop_overlay.set_frame(pixmap, box)
            page.preview_stack.setCurrentWidget(page.crop_overlay)
        finally:
            # 截帧落盘在 tmp/crop/ 的唯一临时文件：加载进 QPixmap 后立即删除，
            # 不在会话期间堆积（旧实现固定 frame.png 且只等页面退出才清）。
            if path:
                try:
                    if is_within_directory(path, tmp_dir() / 'crop'):
                        Path(path).unlink(missing_ok=True)
                except (OSError, ValueError) as exc:
                    logger.debug("删除截帧临时文件失败: %s", exc)

    def on_box_changed(self, x: int, y: int, w: int, h: int):
        """覆盖层 → 数值框 / 模型（blockSignals 防回环，再走统一更新路径）"""
        page = self.page
        if not self.mode:
            return
        for spin, value in ((page.spin_crop_x, x), (page.spin_crop_y, y),
                            (page.spin_crop_w, w), (page.spin_crop_h, h)):
            spin.blockSignals(True)
            spin.setValue(int(value))
            spin.blockSignals(False)
        page._on_picture_changed()

    def on_applied(self):
        page = self.page
        self.apply = True
        self.exit(apply=True)
        page.status_message.emit("已应用框选裁剪")

    def on_cancelled(self):
        self.apply = False
        self.exit(apply=False)

    def forget_worker(self, worker):
        """worker 自然结束后清引用，避免退出时对已销毁对象调 cancel()"""
        if self.worker is worker:
            self.worker = None

    def exit(self, apply: bool):
        """按钮未按下（程序化路径）时直接走退出逻辑，避免 toggled 不触发"""
        self.apply = apply
        if self.page.btn_crop_box.isChecked():
            self.page.btn_crop_box.setChecked(False)
        else:
            self.on_mode_toggled(False)

    def push_to_overlay(self):
        """数值框 / 模型 → 覆盖层（程序化回填，不发消息）"""
        page = self.page
        if not self.mode:
            return
        crop = page._model.crop()
        page.crop_overlay.set_crop(
            (crop[2], crop[3], crop[0], crop[1]) if crop else None)

    def shutdown(self):
        """页面关闭：取消并收尾截帧 worker（超时进 _pending_workers）。"""
        page = self.page
        worker = self.worker
        self.worker = None
        if worker is not None:
            try:
                worker.cancel()
            except RuntimeError:
                pass
            page._stop_worker(worker, wait_ms=2000)
