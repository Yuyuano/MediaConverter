"""剪辑页序列控制器（P2 GUI #18）：时间轴序列状态与编辑操作。

从 ``EditPage`` 拆出的序列状态机：

* 状态：``sequence``（``core.sequence.Sequence``，唯一序列事实来源）、
  ``selected``（当前选中段）、``media_path``（当前段源路径）、``duration``、
  ``multi_clip``（是否多段）、``pending_append``（外部入口待追加源）、
  ``pending_clip_adds``（信息未返回前多次拖入的 ``{path: [index, ...]}``）；
* 行为：``append_clip`` / ``on_pool_activated`` / ``on_clip_dropped`` /
  ``on_clip_selected`` / ``clip_offset`` / ``select_sequence_clip`` /
  ``refresh_keyframes_for_selected`` / ``refresh_timeline`` /
  ``remove_selected_clip`` / ``remove_clip_at`` / ``stop_playback_for_edit`` /
  ``split_at_playhead`` / ``on_clip_split_requested`` / ``split_sequence_at`` /
  ``position_playhead_at_clip_start`` / ``on_clip_moved`` / ``global_playhead``。

导入 / 信息探测 / 视频池缓存（``_pool_info``、雪碧图、关键帧 / 轨道探测）仍在
``EditPage``；控制器通过 ``page`` 引用调用它们。``EditPage`` 保留同名属性
（property，读写转发到控制器）与方法转发，旧调用与测试直接访问不变。
"""
from __future__ import annotations

import os
from dataclasses import replace as dataclass_replace
from pathlib import Path
from typing import Optional

from core.edit import format_timecode
from core.sequence import MIN_CLIP_SPAN, Sequence
from gui.widgets.timeline import TimelineClip

try:  # 与页面同一套代理缓存单例（模块级）
    from core import proxy_cache
except ImportError:  # pragma: no cover - proxy_cache 是 core 的稳定模块
    proxy_cache = None


class SequenceController:
    """时间轴序列状态机（追加 / 选中 / 删除 / 裁断 / 换位 / 刷新视图）。"""

    def __init__(self, page):
        self.page = page
        self.sequence = Sequence()
        self.selected = -1
        self.media_path = ''
        self.duration = 0.0
        self.multi_clip = False
        self.pending_append = ''
        self.pending_clip_adds = {}

    # ── 追加 / 选中 ─────────────────────────────────────
    def append_clip(self, path: str, index: Optional[int] = None) -> bool:
        """把视频池里的一个视频追加/插入到时间轴"""
        page = self.page
        info = page._pool_info.get(path)
        recorded = page._pool_stamps.get(path)
        if (info is not None and recorded is not None
                and recorded != page._source_stamp(path)):
            # 源文件在入池后被替换：旧摘要 / 轨道不可再用，重新探测
            page._invalidate_source(path)
            info = None
        if info is None:
            self.pending_clip_adds.setdefault(path, []).append(index)
            page._start_info_worker(path)
            return False
        clip = page._clip_from_info(path, info)
        if clip is None:
            page.status_message.emit(f"无法加入时间轴：{Path(path).name}")
            return False
        if index is None or index < 0 or index > len(self.sequence.clips):
            index = len(self.sequence.clips)
        self.sequence.add(clip, index)
        page._select_sequence_clip(index)
        page._refresh_timeline()
        page._start_timeline_workers()
        page._ensure_preview()
        page._update_export_preview()
        page.status_message.emit(f"已加入时间轴: {Path(path).name}")
        return True

    def on_pool_activated(self, path: str):
        self.append_clip(path)

    def on_clip_dropped(self, source: str, index: int):
        self.append_clip(os.path.abspath(source), index)

    def on_clip_selected(self, index: int):
        """时间轴选中某段（右键菜单 / 程序化选择）→ 走「切段 + 定位」

        与鼠标点击共用 `_on_seek_requested`：切源用 `loadfile(start=...)`
        定位，且播放中切换不会把播放悄悄暂停。
        """
        if not (0 <= index < len(self.sequence.clips)):
            return
        self.page._on_seek_requested(self.clip_offset(index))

    def clip_offset(self, index: int) -> float:
        return sum(clip.span for clip in self.sequence.clips[:index])

    def select_sequence_clip(self, index: int,
                             position: Optional[float] = None):
        """选中第 ``index`` 段并同步预览 / 参数。

        Args:
            index: 段序号
            position: 切到该段后预览要定位到的源内秒数（``None`` = 段入点）；
                跨段点击时间轴时把「切源 + 定位」合并成一次 loadfile(start)
        """
        page = self.page
        clips = self.sequence.clips
        if not clips:
            self.selected = -1
            self.media_path = ''
            return
        if page._crop_mode:
            # 切段后定格帧失效：按取消语义退出框选
            page._crop_apply = False
            page.btn_crop_box.setChecked(False)
        index = max(0, min(int(index), len(clips) - 1))
        previous_source = self.media_path
        clip = clips[index]
        self.selected = index
        # 切段即停止正在跑的分析：旧结果属于上一段，不能再写进当前段入出点
        if page._analysis_worker is not None:
            page._stop_analysis()
        # 切换选段后重新建立播放基准（避免上一段的 time_pos 被当成段尾）
        page._last_play_pos = None
        page._play_armed = True
        self.media_path = clip.source
        self.duration = clip.duration or self.duration
        page._file_info = page._pool_info.get(clip.source, {})
        page._model = dataclass_replace(page._model,
                                        start=clip.start, end=clip.end)
        page._sync_controls_from_model()
        page.timeline.set_selected_clip(index)
        page.timeline.set_playhead(self.clip_offset(index) + clip.start)
        page.label_media.setText(Path(clip.source).name)
        page.label_time.setText(format_timecode(
            self.clip_offset(index) + clip.start))
        page.label_duration.setText(
            f"/ {format_timecode(self.sequence.total_duration())}")
        page.btn_remove_clip.setEnabled(True)
        page._refresh_keyframes_for_selected()
        if page._pipeline is not None and not page._pipeline.closed:
            page._open_pipeline_source(page._preview_source_for(clip),
                                       position=position)
        # 「不缓存」模式：离开上一段后删除它的临时代理，避免长期占磁盘
        if (previous_source and previous_source != clip.source
                and page._proxy_cache_mode == 'off'):
            if proxy_cache is not None:
                proxy_cache.remove(previous_source)
            page._proxy_paths.pop(previous_source, None)
            page._proxy_sizes.pop(previous_source, None)
        page._ensure_proxy_for_clip(clip)
        page._update_proxy_indicator()

    # ── 视图刷新 ────────────────────────────────────────
    def refresh_keyframes_for_selected(self):
        page = self.page
        offset = self.clip_offset(max(0, self.selected))
        frames = page._keyframes_by_source.get(self.media_path, [])
        page._keyframes = list(frames)
        page.timeline.set_keyframes([offset + frame for frame in frames])

    def refresh_timeline(self):
        """把 core 序列映射成时间轴视图并同步多段相关的 UI 状态"""
        page = self.page
        view_clips = [
            TimelineClip(source=clip.source,
                         name=Path(clip.source).name,
                         start=clip.start, end=clip.end,
                         duration=clip.duration,
                         sprites=page._sprites_by_source.get(clip.source))
            for clip in self.sequence.clips
        ]
        page.timeline.set_sequence(view_clips, selected=self.selected)
        page._refresh_keyframes_for_selected()
        multi = len(view_clips) > 1
        page.advanced_card.setEnabled(not multi)
        page.advanced_card.set_hint(
            "多段序列暂不支持高级处理" if multi else "按需展开")
        if multi and page.check_stream_copy.isChecked():
            page.check_stream_copy.setChecked(False)
        page.check_stream_copy.setEnabled(not multi)
        self.multi_clip = multi
        page._sequence_dirty = bool(self.sequence.clips)
        page.btn_split.setEnabled(bool(view_clips) and self.selected >= 0)
        page.btn_remove_clip.setEnabled(bool(view_clips) and self.selected >= 0)
        page.label_duration.setText(
            f"/ {format_timecode(self.sequence.total_duration())}")
        page._update_export_preview()

    # ── 删除 ────────────────────────────────────────────
    def remove_selected_clip(self):
        if self.selected < 0:
            return
        self.remove_clip_at(self.selected)

    def remove_clip_at(self, index: int):
        """移除第 ``index`` 段（时间轴右键菜单 / Delete 快捷键共用）"""
        page = self.page
        try:
            position = int(index)
        except (TypeError, ValueError):
            return
        clips = self.sequence.clips
        if not clips or not (0 <= position < len(clips)):
            return
        page._stop_playback_for_edit()
        removed = self.sequence.remove(position)
        if removed is None:
            return
        if self.sequence.clips:
            previous = self.selected
            self.selected = (previous - 1 if position < previous
                             else min(previous, len(self.sequence.clips) - 1))
            self.selected = max(0, min(self.selected,
                                       len(self.sequence.clips) - 1))
            page._select_sequence_clip(self.selected)
        else:
            self.selected = -1
            page._reset_sequence_state()
        page._refresh_timeline()
        page._prune_source_caches()
        page._update_export_preview()
        page.status_message.emit(f"已移除片段: {Path(removed.source).name}")

    def stop_playback_for_edit(self):
        """编辑序列（加段 / 删段 / 换位）前停掉播放，并清空段尾判定基准"""
        page = self.page
        if page._pipeline is not None and not page._pipeline.closed:
            page._pipeline.set_paused(True)
        page._play_timer.stop()
        page._last_play_pos = None
        page._play_armed = True
        page.btn_play.setText("播放")

    # ── 裁剪：在某个位置把片段裁成前后两段 ────────────────
    def split_at_playhead(self):
        """「裁剪」按钮 / Ctrl+K：从游标位置把所在片段裁剪为两段"""
        if not self.sequence.clips:
            self.page.status_message.emit("请先把视频拖到时间轴")
            return False
        return self.split_sequence_at(self.page.timeline.playhead)

    def on_clip_split_requested(self, seconds: float):
        """时间轴中键点击：在鼠标位置裁断所在片段"""
        self.split_sequence_at(seconds)

    def split_sequence_at(self, seconds: float) -> bool:
        """在序列时间 ``seconds`` 处把所在片段裁成前后两段。

        鼠标中键（鼠标位置）与「裁剪」按钮（游标位置）共用。裁断后选中后一段
        并把预览定位到裁断点，两段紧邻、播放可无缝续接；总时长与导出内容不变。
        空轨道 / 片段边界 / 距片段两端不足 ``MIN_CLIP_SPAN`` 时提示并返回
        ``False``（序列保持原样）。
        """
        page = self.page
        if not self.sequence.clips:
            page.status_message.emit("请先把视频拖到时间轴")
            return False
        index, local = self.sequence.locate(seconds)
        if index < 0:
            return False
        clip = self.sequence.clips[index]
        source_time = clip.start + local
        new_index = self.sequence.split(index, source_time)
        if new_index is None:
            page.status_message.emit(
                "无法裁剪：请把鼠标/游标移到片段内部，"
                f"距两端至少 {MIN_CLIP_SPAN:g} 秒")
            return False
        page._stop_playback_for_edit()
        self.selected = new_index
        page._refresh_timeline()
        page._select_sequence_clip(new_index, position=source_time)
        page._position_playhead_at_clip_start(new_index)
        boundary = self.clip_offset(new_index)
        page.status_message.emit(
            f"已裁剪为两段：{format_timecode(boundary)}")
        return True

    def position_playhead_at_clip_start(self, index: int):
        """裁断后把游标 / 预览停在新段起点（同一素材不重开，直接精确 seek）。

        不经过 ``Sequence.locate`` 重定位：浮点求和在段边界上可能差 1 ulp，
        直接按新段起点定位才不会偶发落到前一段。
        """
        page = self.page
        clip = self.sequence.clips[index]
        offset = self.clip_offset(index)
        page._play_timer.stop()
        page._last_play_pos = None
        page._play_armed = True
        page.btn_play.setText("播放")
        page.timeline.set_playhead(offset)
        page.label_time.setText(format_timecode(offset))
        if page._pipeline is None or page._pipeline.closed:
            return
        desired = page._preview_source_for(clip)
        if page._pipeline_source == desired:
            page._pipeline.seek(clip.start, exact=True)
        page._pipeline.set_ab_loop(
            clip.start,
            clip.end if clip.end is not None else clip.out_point)
        page._pipeline.set_paused(True)

    # ── 换位 ────────────────────────────────────────────
    def on_clip_moved(self, from_index: int, to_index: int):
        """时间轴拖拽换位：插入序号 → ``Sequence.move`` 的最终下标

        时间轴 ``clip_moved(from, insert)`` 的 insert 是「插到第几段之前」
        （当前列表语义）；``Sequence.move`` 的 to 是移动后的最终下标，
        向右移时 insert 需减 1。换位后选中被移动的段并保持缩放。
        """
        page = self.page
        clips = self.sequence.clips
        try:
            source = int(from_index)
            target = int(to_index)
        except (TypeError, ValueError):
            return
        if not (0 <= source < len(clips)):
            return
        target = max(0, min(target, len(clips)))
        final = target - 1 if target > source else target
        if final == source:
            return
        page._stop_playback_for_edit()
        if not self.sequence.move(source, final):
            return
        self.selected = final
        page._refresh_timeline()
        page._select_sequence_clip(final)
        page._start_timeline_workers()
        page._update_export_preview()
        page.status_message.emit(
            f"已调整片段顺序：{Path(clips[final].source).name} → "
            f"第 {final + 1} 段")

    def global_playhead(self) -> float:
        """当前播放游标的序列时间（选段内偏移 + 段起点）"""
        page = self.page
        if not self.sequence.clips or self.selected < 0:
            return 0.0
        clip = self.sequence.clips[self.selected]
        local = (page._pipeline.time_pos if page._pipeline is not None
                 else max(0.0, page._model.start))
        return self.clip_offset(self.selected) + min(max(0.0, local),
                                                     clip.span)
