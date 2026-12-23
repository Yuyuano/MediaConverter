"""剪辑页导出控制器（P2 GUI #18）：格式 / 输出目录 / 导出计划 / 命令预览。

从 ``EditPage`` 拆出的导出状态机：

* 状态：``worker``（当前导出线程）、``last_segments``（最近一次分段输出）、
  ``last_output``（最近一次输出文件）；
* 行为：``_format`` → ``_on_format_changed`` / 流复制提示 / ``_output_dir``
  （纯解析）与 ``_ensure_output_dir``（导出前创建）/ ``_update_export_preview`` /
  ``_build_export_options`` / ``_on_export`` / ``_start_export`` /
  ``_start_export_plan`` / ``_on_export_done`` / ``_on_preview_command`` /
  ``_open_output_dir``。

为保持既有测试对 ``gui.pages.edit_page.<名字>`` 的 patch 仍生效（``QMessageBox``、
``build_export_plan``、``build_sequence_plan``、``ConvertWorker``、
``EditExportWorker``、``pc``、``QFileDialog``），这些符号在调用时经
``_page_module()`` 从 ``edit_page`` 模块取，而不是在导入期绑定。
"""
from __future__ import annotations

import logging
import os
from dataclasses import replace as dataclass_replace
from pathlib import Path
from typing import Optional

from PyQt6.QtCore import Qt

from core.options import ConvertOptions
from core.options_builder import merge_options
from gui.helpers import (
    escape_rich_text, format_command_preview, resolve_output_dir, unique_path,
)

logger = logging.getLogger('MediaConverter')

#: 关键帧对齐容差（秒）：流复制切点与关键帧的最大偏差
KEYFRAME_TOLERANCE = 0.05


def _page_module():
    """延迟取 ``edit_page`` 模块：让测试对模块级符号的 patch 继续生效。"""
    from gui.pages import edit_page
    return edit_page


class ExportController:
    """剪辑页导出状态机（单段 / 高级处理 / 多段 concat / 命令预览）。"""

    def __init__(self, page):
        self.page = page
        self.worker = None
        self.last_segments = []
        self.last_output = ''

    # ── 格式 / 流复制 / 输出目录 ────────────────────────
    def format(self) -> str:
        return str(self.page.combo_format.currentData() or 'mp4')

    def on_format_changed(self, _index: int):
        page = self.page
        if page._syncing:
            return
        page._sequence_dirty = True
        self.apply_format_baseline()
        self.update_export_preview()

    def apply_format_baseline(self):
        """换格式时把质量恢复成该格式的默认基线（与转换页一致）"""
        page = self.page
        try:
            baseline = page._converter.get_default_opts(self.format(), 'video')
        except (AttributeError, TypeError, ValueError):
            baseline = None
        if baseline is not None and baseline.quality is not None:
            page.spin_quality.setValue(int(baseline.quality))

    def on_stream_copy_toggled(self, checked: bool):
        page = self.page
        self.update_stream_copy_hint()
        page.spin_quality.setEnabled(not checked)
        page.check_gpu.setEnabled(not checked and page._gpu_available)
        page.combo_rate_control.setEnabled(not checked)
        page.check_lookahead.setEnabled(not checked)
        page.spin_lookahead.setEnabled(
            not checked and page.check_lookahead.isChecked())

    def update_stream_copy_hint(self):
        page = self.page
        if not page.check_stream_copy.isChecked():
            page.label_stream_copy.setText("")
            return
        if not page._keyframes:
            page.label_stream_copy.setText(
                "无法校验关键帧：未探测到关键帧列表，导出仍按关键帧切割。")
            return
        if self.stream_copy_cut_ok():
            page.label_stream_copy.setText("入点/出点均已对齐关键帧，可无损导出。")
        else:
            page.label_stream_copy.setText(
                "入点/出点不在关键帧上：流复制只能从最近的关键帧开始，"
                "请按 Shift 拖动手柄吸附，或取消流复制改为重编码。")

    def stream_copy_cut_ok(self) -> bool:
        page = self.page
        if not page._keyframes:
            return True
        end = page._model.end if page._model.end is not None else page._duration
        for cut in (page._model.start, end):
            if not any(abs(frame - cut) <= KEYFRAME_TOLERANCE
                       for frame in page._keyframes):
                return False
        return True

    def output_dir(self) -> Path:
        """输出目录（纯解析，不创建目录）。

        用户填写的目录先过 ``validate_output_dir``，非法则回落源目录；刷新
        输出预览 / 命令预览时会频繁调用，这里绝不能有 ``mkdir`` 副作用
        （P1 GUI #4）。真正开始导出时才走 :meth:`ensure_output_dir` 建目录。
        """
        page = self.page
        text = page.combo_output.currentText().strip()
        directory, _reason = resolve_output_dir(
            text, page._media_path, create=False)
        return directory

    def ensure_output_dir(self) -> Path:
        """导出前解析并创建输出目录；失败回落源目录并提示（仅导出路径调用）。"""
        page = self.page
        text = page.combo_output.currentText().strip()
        directory, reason = resolve_output_dir(
            text, page._media_path, create=True)
        if reason:
            logger.warning("输出目录不可用，已回落源文件目录: %s", reason)
            page.status_message.emit(reason)
        return directory

    def has_unsaved_sequence(self) -> bool:
        """剪辑页是否有尚未导出的序列改动（关闭窗口前提示用）。"""
        page = self.page
        return bool(page._sequence.clips) and bool(page._sequence_dirty)

    def update_export_preview(self):
        page = self.page
        if not page._sequence.clips:
            page.label_output_preview.setText("把视频拖到时间轴后显示输出文件名")
            return
        first = page._sequence.clips[0]
        target = self.output_dir() / (
            f"{Path(first.source).stem}_edited.{self.format()}")
        segment = page._model.segment_seconds
        count = len(page._sequence.clips)
        prefix = f"{count} 段合并 · " if count > 1 else ""
        if segment:
            parts = target.with_name(f'{target.stem}_part_%03d{target.suffix}')
            page.label_output_preview.setText(
                f"{prefix}将分段保存（每 {segment}s）：{parts}")
        else:
            page.label_output_preview.setText(f"{prefix}将保存为：{target}")

    # ── 参数 / 选项 ─────────────────────────────────────
    def needs_advanced_export(self) -> bool:
        model = self.page._model
        return bool(model.has_advanced_effects()
                    or model.audio_track is not None)

    def build_export_options(self) -> ConvertOptions:
        page = self.page
        opts = page._model.to_options(
            self.format(), page._duration,
            stream_copy=page.check_stream_copy.isChecked(),
            quality=page.spin_quality.value())
        try:
            baseline = page._converter.get_default_opts(self.format(), 'video')
        except (AttributeError, TypeError, ValueError):
            baseline = None
        if baseline is not None:
            opts = merge_options(baseline, opts)
        opts.use_gpu = (page.check_gpu.isChecked() and page._gpu_available
                        and not opts.stream_copy)
        opts.rate_control = self.rate_control_value()
        opts.lookahead = self.lookahead_value()
        return opts

    def rate_control_value(self) -> Optional[str]:
        page = self.page
        value = page.combo_rate_control.currentData() if hasattr(
            page, 'combo_rate_control') else None
        return str(value) if value else None

    def lookahead_value(self) -> Optional[int]:
        page = self.page
        if not hasattr(page, 'check_lookahead'):
            return None
        return (page.spin_lookahead.value()
                if page.check_lookahead.isChecked() else None)

    # ── 导出入口 ────────────────────────────────────────
    def on_export(self):
        page = self.page
        mod = _page_module()
        QMessageBox = mod.QMessageBox
        # Ctrl+E 等快捷键会绕过被禁用的按钮：导出进行中（按钮已禁用）时必须
        # 拒绝再次进入，不能静默 cleanup 掉正在跑的 ffmpeg（P1 GUI #1）。
        if page.is_converting() or not page.btn_export.isEnabled():
            QMessageBox.warning(page, "提示", "正在导出，请等待完成或取消后再试")
            return
        if not page._sequence.clips or page._selected < 0:
            QMessageBox.warning(page, "提示",
                                "请先从视频池把视频拖到时间轴")
            return
        clip = page._current_clip()
        if clip is None or clip.duration <= 0:
            QMessageBox.warning(page, "提示", "当前片段信息不完整")
            return
        problems = page._model.validate(clip.duration)
        if problems:
            QMessageBox.warning(
                page, "参数不合法",
                escape_rich_text('\n'.join(str(item) for item in problems)))
            return
        multi = len(page._sequence.clips) > 1
        if multi and self.needs_advanced_export():
            QMessageBox.warning(
                page, "多段序列暂不支持高级处理",
                "多段序列导出目前只支持画面参数（裁剪/旋转/缩放/帧率）与元数据。\n"
                "请先关闭「高级处理」里的变速 / 降噪 / 水印 / 字幕 / 分段等选项，"
                "或只保留一段素材后导出。")
            return
        if multi and page.check_stream_copy.isChecked():
            QMessageBox.warning(
                page, "多段序列不支持流复制",
                "多段合并需要重新编码，请取消「流复制」后再导出。")
            return
        if multi:
            missing = [item.source for item in page._sequence.clips
                       if not os.path.isfile(item.source)]
            if missing:
                QMessageBox.warning(
                    page, "源文件不存在",
                    "以下片段的源文件已不存在，无法导出：\n"
                    + '\n'.join(escape_rich_text(path) for path in missing))
                return
            # 多段导出把当前段的裁剪 / 旋转 / 翻转套用到所有段（core 已知限制）
            if (page._model.crop() or int(page._model.rotate or 0)
                    or page._model.flip_h or page._model.flip_v):
                answer = QMessageBox.question(
                    page, "多段导出提示",
                    "多段序列会把当前段的裁剪 / 旋转 / 翻转参数套用到每一段"
                    "（跨分辨率不做坐标换算）。\n确定继续导出吗？",
                    QMessageBox.StandardButton.Yes
                    | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.Yes)
                if answer != QMessageBox.StandardButton.Yes:
                    page.status_message.emit("已取消多段导出")
                    return
        if (not multi and page.check_stream_copy.isChecked()
                and page._keyframes and not self.stream_copy_cut_ok()):
            QMessageBox.warning(
                page, "剪切点不在关键帧",
                "流复制模式只能从关键帧开始切割，当前入点/出点没有对齐关键帧。\n\n"
                "请拖动时间轴手柄（按住 Shift 吸附关键帧），"
                "或者取消“流复制”改为重新编码导出。")
            return
        first_source = page._sequence.clips[0].source
        output = unique_path(str(
            page._ensure_output_dir() /
            f"{Path(first_source).stem}_edited.{self.format()}"))
        use_gpu = (page.check_gpu.isChecked() and page._gpu_available)
        if multi:
            sequence_model = dataclass_replace(page._model, start=0.0, end=None)
            plan = mod.build_sequence_plan(
                page._converter, page._sequence.clips, output, sequence_model,
                quality=page.spin_quality.value(), use_gpu=use_gpu,
                rate_control=page._rate_control_value(),
                lookahead=page._lookahead_value())
            if plan is None:
                QMessageBox.warning(
                    page, "提示",
                    "无法构建多段导出命令：请确认每段源文件存在、已探测到分辨率 / "
                    "帧率，且片段数不超过 64、命令行长度未超限。")
                return
            page._start_export_plan(plan)
            return
        stream_copy = page.check_stream_copy.isChecked()
        use_gpu = use_gpu and not stream_copy
        if self.needs_advanced_export():
            plan = mod.build_export_plan(
                page._converter, clip.source, output, page._model,
                source_duration=clip.duration,
                quality=page.spin_quality.value(),
                use_gpu=use_gpu,
                rate_control=page._rate_control_value(),
                lookahead=page._lookahead_value(),
                stream_copy=stream_copy)
            if plan is None:
                QMessageBox.warning(page, "提示", "无法构建高级导出命令，请检查参数")
                return
            page._start_export_plan(plan)
            return
        opts = page._build_export_options()
        # 对齐 core 的输出根约束：实际输出目录（含非法目录回落源目录的情形）
        opts.output_dir = str(Path(output).parent)
        page._start_export(output, opts)

    def start_export(self, output_file: str, opts: ConvertOptions):
        page = self.page
        mod = _page_module()
        if page.is_converting():
            page.converter_cleanup_for_new_task()
        page._prepare_export_start()
        # 普通单段导出不清空旧分段记录会让 _on_export_done 误报上一次分段目录
        self.last_segments = []
        # 取消授权在 UI 线程、派发 worker 之前（worker 内清标志会吞掉用户取消）
        page._converter.reset_cancellation()
        worker = mod.ConvertWorker(
            page._converter, page._media_path, output_file, opts)
        page._worker = worker
        page._wire_export_worker(worker)
        page.status_message.emit("正在导出…")
        worker.start()

    def start_export_plan(self, plan):
        page = self.page
        mod = _page_module()
        if page.is_converting():
            page.converter_cleanup_for_new_task()
        page._prepare_export_start()
        self.last_segments = []
        # 同上：高级 / 多段导出也在 UI 线程完成取消授权
        page._converter.reset_cancellation()
        worker = mod.EditExportWorker(
            page._converter, plan, page._media_path)
        page._worker = worker
        page._wire_export_worker(worker)
        worker.segments_ready.connect(page._on_segments_ready)
        page.status_message.emit("正在导出（高级处理）…")
        worker.start()

    def prepare_export_start(self):
        page = self.page
        if page._pipeline is not None:
            page._pipeline.set_paused(True)
            page._play_timer.stop()
            page.btn_play.setText("播放")
        page.progress_panel.clear()
        page.progress_panel.set_converting(True)
        page.btn_export.setEnabled(False)
        page.btn_open_out.setVisible(False)

    def wire_export_worker(self, worker):
        page = self.page
        worker.log.connect(page.progress_panel.append_log)
        worker.progress.connect(page.progress_panel.append_progress)
        worker.progress_pct.connect(page.progress_panel.set_progress_pct)
        worker.eta.connect(page.progress_panel.set_eta)
        worker.done.connect(page._on_export_done)

    def converter_cleanup_for_new_task(self):
        """旧导出仍在跑：按转换页同样方式收尾（杀 ffmpeg + 等线程）"""
        page = self.page
        worker = page._worker
        if worker is None:
            return
        try:
            worker.done.disconnect()
            worker.log.disconnect()
            worker.progress.disconnect()
            worker.progress_pct.disconnect()
            worker.eta.disconnect()
        except (TypeError, RuntimeError):
            pass
        segments_signal = getattr(worker, 'segments_ready', None)
        if segments_signal is not None:
            try:
                segments_signal.disconnect()
            except (TypeError, RuntimeError):
                pass
        page._converter.cleanup()
        page._stop_worker(worker)
        page._worker = None

    def on_segments_ready(self, files):
        self.last_segments = list(files or [])

    def on_export_done(self, success: bool, output_path: str):
        page = self.page
        page._retire_worker(page._worker)
        page._worker = None
        page.progress_panel.set_converting(False)
        page.progress_panel.set_eta('')
        page.btn_export.setEnabled(True)
        if success:
            page.progress_panel.set_progress(100)
            page.progress_panel.set_status("完成", "success")
            if self.last_segments:
                folder = str(Path(self.last_segments[0]).parent)
                page.progress_panel.append_log(
                    'info', f'完成! 已分段导出到: {folder}')
                page.status_message.emit(
                    f"导出完成：{len(self.last_segments)} 段")
                self.last_output = self.last_segments[0]
            else:
                page.progress_panel.append_log(
                    'info', f'完成! 输出: {output_path}')
                page.status_message.emit("导出完成")
                self.last_output = output_path or ''
            page.conversion_done.emit()
            page.btn_open_out.setVisible(bool(self.last_output))
            page._sequence_dirty = False
        else:
            page.progress_panel.set_status("失败", "error")
            page.progress_panel.append_log('error', '导出失败')
            page.status_message.emit("导出失败")

    def on_preview_command(self):
        page = self.page
        mod = _page_module()
        QMessageBox = mod.QMessageBox
        if not page._sequence.clips or page._selected < 0:
            QMessageBox.warning(page, "提示",
                                "请先从视频池把视频拖到时间轴")
            return
        clip = page._current_clip()
        if clip is None:
            return
        first_source = page._sequence.clips[0].source
        output = unique_path(str(
            page._output_dir() /
            f"{Path(first_source).stem}_edited.{self.format()}"))
        multi = len(page._sequence.clips) > 1
        if multi:
            plan = mod.build_sequence_plan(
                page._converter, page._sequence.clips, output,
                dataclass_replace(page._model, start=0.0, end=None),
                quality=page.spin_quality.value(),
                use_gpu=(page.check_gpu.isChecked() and page._gpu_available),
                rate_control=page._rate_control_value(),
                lookahead=page._lookahead_value())
            cmd = plan.cmd if plan is not None else None
        elif self.needs_advanced_export():
            plan = mod.build_export_plan(
                page._converter, clip.source, output, page._model,
                source_duration=clip.duration,
                quality=page.spin_quality.value(),
                use_gpu=(page.check_gpu.isChecked() and page._gpu_available),
                rate_control=page._rate_control_value(),
                lookahead=page._lookahead_value(),
                stream_copy=page.check_stream_copy.isChecked())
            cmd = plan.cmd if plan is not None else None
        else:
            cmd = page._converter.build_command(
                clip.source, output, page._build_export_options())
        if cmd is None:
            QMessageBox.warning(
                page, "提示",
                "无法构建命令，请检查参数（多段时请确认源文件存在且片段数不超过 64）")
            return
        text = format_command_preview(cmd)
        box = QMessageBox(page)
        box.setWindowTitle("FFmpeg 命令预览")
        # 命令里含用户可控的路径 / 水印文本：必须纯文本，禁止 HTML 注入
        box.setTextFormat(Qt.TextFormat.PlainText)
        box.setText(text)
        box.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        try:
            box.exec()
        finally:
            box.deleteLater()

    def browse_dir(self):
        page = self.page
        mod = _page_module()
        directory = mod.QFileDialog.getExistingDirectory(page, "选择输出目录")
        if directory:
            page.combo_output.setCurrentText(directory)

    def open_output_dir(self):
        page = self.page
        mod = _page_module()
        if not self.last_output:
            return
        folder = str(Path(self.last_output).parent)
        if not os.path.isdir(folder):
            mod.QMessageBox.warning(
                page, "提示", escape_rich_text(f"目录不存在:\n{folder}"))
            return
        if not mod.pc.open_path(folder):
            page.status_message.emit("无法打开输出目录")
