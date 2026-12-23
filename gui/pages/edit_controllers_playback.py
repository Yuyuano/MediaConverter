"""剪辑页播放控制器（P2 GUI #18）：跨段播放 / 游标轮询 / 定位 / 逐帧 / 关键帧跳转。

从 ``EditPage`` 拆出的播放状态机：

* 状态：``last_play_pos``（ab-loop 回绕检测基准；``None`` = 下一次重新定基准）、
  ``armed``（切源后等新素材就绪，``False`` 时不做段尾判定，避免拿旧源残留时间
  误跳段）；
* 行为：``toggle_play`` / ``on_play_tick`` / ``reached_clip_end`` /
  ``advance_to_next_clip`` / ``on_seek_requested`` / ``frame_step`` /
  ``jump_keyframe``。

控制器只通过 ``page`` 引用操作预览管线、时间轴、按钮与 ``_play_timer``；
``EditPage`` 保留同名属性（property）与方法转发，旧调用与测试无需改动。
"""
from __future__ import annotations

from typing import Optional

from core.edit import format_timecode
from gui import design as D

#: 播放头轮询间隔（ms）——mpv 属性读取线程安全，60ms ≈ 16fps 的游标刷新
PLAYHEAD_POLL_MS = D.EDIT_PLAYHEAD_POLL_MS

#: 跨段续接：距段尾多少秒内就切下一段。必须大于轮询间隔（60ms），
#: 否则 ab-loop 在段尾回绕时轮询可能一次都采不到段尾位置（旧实现用 0.02s，
#: 实测第一段播完会直接循环回开头、而不是续接第二段）。
PLAY_END_GUARD = 0.12

#: ab-loop 回绕检测的倒退阈值（秒）：轮询错过段尾时用 time_pos 倒退兜底
PLAY_WRAP_GUARD = 0.35


class PlaybackController:
    """剪辑页播放状态机（跨段续接 / 段尾判定 / 定位 / 逐帧 / 关键帧跳转）。"""

    def __init__(self, page):
        self.page = page
        self.last_play_pos: Optional[float] = None
        self.armed = True

    # ── 播放 / 暂停 ─────────────────────────────────────
    def toggle_play(self):
        page = self.page
        if page._pipeline is None:
            return
        clip = page._current_clip()
        if clip is not None:
            page._open_pipeline_source(page._preview_source_for(clip))
        page._pipeline.toggle_pause()
        offset = page._clip_offset(max(0, page._selected))
        if page._pipeline.paused:
            page.btn_play.setText("播放")
            page._play_timer.stop()
            self.last_play_pos = None
            self.armed = True
            global_time = offset + min(
                max(0.0, page._pipeline.time_pos),
                clip.span if clip is not None else 0.0)
            page.timeline.set_playhead(global_time)
            page.label_time.setText(format_timecode(global_time))
        else:
            page.btn_play.setText("暂停")
            # 从当前位置重新建立段尾判定基准，避免暂停期间拖动游标后误判
            self.last_play_pos = None
            self.armed = True
            page._play_timer.start()

    def on_play_tick(self):
        page = self.page
        clip = page._current_clip()
        if page._pipeline is None or clip is None:
            page._play_timer.stop()
            self.last_play_pos = None
            return
        offset = page._clip_offset(page._selected)
        local = page._pipeline.time_pos
        playing = not page._pipeline.paused
        last = self.last_play_pos
        self.last_play_pos = local
        if playing:
            if not self.armed:
                # 刚切到新素材：mpv 的 loadfile 是异步的，time_pos 可能还残留旧
                # 素材的段尾值。等位置回到新段内再做段尾判定，避免连续跳段。
                arm_limit = max(clip.start,
                                clip.out_point - PLAY_END_GUARD * 2.0)
                if local <= arm_limit:
                    self.armed = True
                    # 刚武装的这一拍：last 还是切源前的旧 time_pos，不参与回绕判定
                    last = None
                else:
                    page.timeline.set_playhead(offset)
                    page.label_time.setText(format_timecode(offset))
                    return
            if self.reached_clip_end(clip, local, last):
                if self.advance_to_next_clip():
                    return
        else:
            # 暂停时不做段尾判定；恢复播放时由 toggle_play 重新定基准
            self.last_play_pos = None
            self.armed = True
        global_time = offset + min(max(0.0, local), clip.span)
        page.timeline.set_playhead(global_time)
        page.label_time.setText(format_timecode(global_time))
        if page._pipeline.idle_active and page._pipeline.paused:
            page._play_timer.stop()
            page.btn_play.setText("播放")

    # ── 段尾判定 / 跨段续接 ─────────────────────────────
    @staticmethod
    def reached_clip_end(clip, local: float,
                         last: Optional[float]) -> bool:
        """播放位置是否已到当前段结尾。

        两个判据：

        * 提前量 ``PLAY_END_GUARD``：ab-loop 到出点会立刻回绕，60ms 轮询
          不能保证采到出点前的最后一帧，提前一点切段才不会直接循环回开头；
        * ``time_pos`` 明显倒退：轮询错过提前量时，回绕本身作为兜底。

        用源内出点 ``clip.out_point`` 而不是 ``clip.span``：入点不为 0 的片段
        mpv 的 ``time_pos`` 从入点开始，直接和 span 比会提前跳段。
        """
        if local >= clip.out_point - PLAY_END_GUARD:
            return True
        return last is not None and local < last - PLAY_WRAP_GUARD

    def advance_to_next_clip(self) -> bool:
        """当前段播完 → 切到下一段继续播放；已是最后一段返回 ``False``"""
        page = self.page
        next_index = page._selected + 1
        if next_index >= len(page._sequence.clips):
            return False
        if page._pipeline is None or page._pipeline.closed:
            return False
        next_clip = page._sequence.clips[next_index]
        # 与点击切换一致：切源 + 定位合并成 loadfile(start=...)
        page._select_sequence_clip(next_index, position=next_clip.start)
        page._start_timeline_workers()
        if not page._open_pipeline_source(page._preview_source_for(next_clip)):
            return False
        page._pipeline.set_paused(False)
        page._pipeline.seek(next_clip.start, exact=True)
        # 同一素材的不同段切源是空操作，ab-loop 必须显式改到新段范围，
        # 否则播到旧段出点会回绕（表现为又跳回上一段开头）。
        page._pipeline.set_ab_loop(next_clip.start, next_clip.end)
        # 新素材是异步加载的：先关掉段尾判定，等位置落回新段内再恢复
        self.last_play_pos = None
        self.armed = False
        page._play_timer.start()
        page.btn_play.setText("暂停")
        return True

    # ── 定位 / 逐帧 / 关键帧 ────────────────────────────
    def on_seek_requested(self, seconds: float):
        """时间轴上的序列时间 → 选段 + 段内 seek（跨段自动切源）"""
        page = self.page
        if not page._sequence.clips:
            return
        was_playing = (page._pipeline is not None
                       and not page._pipeline.closed
                       and not page._pipeline.paused)
        index, local = page._sequence.locate(float(seconds))
        if index < 0:
            return
        target = page._sequence.clips[index]
        local = min(max(0.0, local), target.span)
        seek_position = target.start + local
        if index != page._selected:
            # 切段与定位一起做：loadfile(start=...) 保证异步加载后落在目标位置
            page._select_sequence_clip(index, position=seek_position)
            page._start_timeline_workers()
        clip = page._current_clip()
        if clip is None:
            return
        global_time = page._clip_offset(index) + local
        page.timeline.set_playhead(global_time)
        page.label_time.setText(format_timecode(global_time))
        if page._pipeline is not None:
            desired = page._preview_source_for(clip)
            if page._pipeline_source != desired:
                # 切源与定位合并成一次 loadfile(start=...)：异步加载期间单独
                # 发的 seek 可能被丢掉（点击其它段会停在片段开头）
                page._open_pipeline_source(desired,
                                           position=seek_position)
            else:
                page._pipeline.seek(seek_position, exact=True)
            page._pipeline.set_ab_loop(clip.start, clip.end)
            if was_playing:
                # 切段 / 切源会临时暂停播放，seek 后恢复
                page._pipeline.set_paused(False)
                page._play_timer.start()
                page.btn_play.setText("暂停")
            else:
                page._pipeline.set_paused(True)
                page._play_timer.stop()
                page.btn_play.setText("播放")
            self.last_play_pos = None
            self.armed = not was_playing

    def frame_step(self, direction: int):
        page = self.page
        if page._pipeline is None:
            return
        page._pipeline.frame_step(direction)
        self.last_play_pos = None
        local = page._pipeline.time_pos
        offset = page._clip_offset(max(0, page._selected))
        clip = page._current_clip()
        span = clip.span if clip is not None else local
        global_time = offset + min(max(0.0, local), span)
        page.timeline.set_playhead(global_time)
        page.label_time.setText(format_timecode(global_time))

    def jump_keyframe(self, direction: int):
        page = self.page
        if not page._keyframes:
            page.status_message.emit("尚未探测到关键帧")
            return
        current = page.timeline.playhead
        target = page.timeline.next_keyframe(current, direction)
        if target is None:
            return
        page._on_seek_requested(target)
