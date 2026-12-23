import json
import threading
import logging
from contextlib import contextmanager
from dataclasses import asdict
from datetime import datetime
from typing import Optional, List, Dict

from .atomic import MAX_JSON_FILE_BYTES, atomic_write_text, file_lock, read_json_limited
from .options import ConvertOptions
from .constants import MAX_HISTORY_RECORDS
from .paths import extended_path, history_dir as runtime_history_dir

logger = logging.getLogger('MediaConverter')

#: 历史文件最多读取的记录条数（``set_max_records`` 上限为 1000；超出部分忽略并告警）
MAX_HISTORY_FILE_RECORDS = 1000


class HistoryManager:
    """转换历史记录管理器"""

    # 多个 ConvertPage / 批量线程各自持有 HistoryManager 实例；文件级读改写
    # 必须跨实例串行，否则并发 add_record 会互相覆盖。跨进程另由 ``file_lock``
    # 的 OS 文件锁保证（锁文件 ``history/.history.json.lock``）。
    _write_lock = threading.Lock()

    def __init__(self):
        # 统一走 core.paths：程序目录不可写时（只读安装）自动回落用户数据目录
        self.history_dir = runtime_history_dir()
        self.history_file = self.history_dir / "history.json"
        self.max_history = MAX_HISTORY_RECORDS
        self._lock = threading.Lock()

    def _ensure_dir(self):
        extended_path(self.history_dir).mkdir(parents=True, exist_ok=True)

    @staticmethod
    def _clamp_limit(limit: object) -> int:
        try:
            value = int(limit)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            return MAX_HISTORY_RECORDS
        return max(1, min(MAX_HISTORY_FILE_RECORDS, value))

    def _limit(self) -> int:
        return self._clamp_limit(self.max_history)

    @contextmanager
    def _exclusive(self):
        """串行化读-改-写：类锁 → 实例锁 → 跨进程文件锁（顺序固定，无嵌套）。"""
        with self._write_lock:
            with self._lock:
                with file_lock(self.history_file):
                    yield

    def _read_records(self, limit: Optional[int] = None,
                      cap: bool = True) -> List[Dict]:
        """读取原始记录（不按 ``max_history`` 截断；供 trim / add 等内部使用）。

        ``cap=False`` 仅供 :meth:`trim` 统计文件里超出上限的条目数，以便一次写回
        把它们真正裁掉。
        """
        try:
            data = read_json_limited(self.history_file)
        except FileNotFoundError:
            return []
        except (OSError, ValueError, TypeError, RecursionError) as e:
            logger.warning(f"加载历史记录失败: {e}")
            return []
        if not isinstance(data, dict) or not isinstance(data.get('recent'), list):
            logger.warning(f"历史记录结构异常，已重置: {self.history_file}")
            return []
        raw_records = data['recent']
        if cap and len(raw_records) > MAX_HISTORY_FILE_RECORDS:
            logger.warning(
                "历史记录条数异常（%d > %d），仅保留前 %d 条: %s",
                len(raw_records), MAX_HISTORY_FILE_RECORDS,
                MAX_HISTORY_FILE_RECORDS, self.history_file)
            raw_records = raw_records[:MAX_HISTORY_FILE_RECORDS]
        # 元素类型也要校验：{"recent": ["x"]} 这类"合法 JSON、非法结构"会让
        # 后续 add_record 在 h.get(...) 处抛 AttributeError，导致每次转换都失败。
        records = [item for item in raw_records if isinstance(item, dict)]
        if limit is not None:
            records = records[:max(0, int(limit))]
        return records

    def _write_records_locked(self, history: List[Dict]) -> None:
        """在已持有 ``_exclusive()`` 的前提下写盘（超限时丢弃最旧记录以保持可读）。"""
        self._ensure_dir()
        trimmed = list(history)
        payload = json.dumps({'recent': trimmed}, ensure_ascii=False, indent=2)
        while (len(payload.encode('utf-8')) > MAX_JSON_FILE_BYTES
               and len(trimmed) > 1):
            trimmed.pop()
            logger.warning("历史记录超过 %d 字节上限，丢弃最旧记录后重试",
                           MAX_JSON_FILE_BYTES)
            payload = json.dumps({'recent': trimmed}, ensure_ascii=False, indent=2)
        if len(payload.encode('utf-8')) > MAX_JSON_FILE_BYTES:
            logger.error("单条历史记录超过 %d 字节上限，放弃保存: %s",
                         MAX_JSON_FILE_BYTES, self.history_file)
            return
        try:
            atomic_write_text(self.history_file, payload)
        except OSError as e:
            logger.error(f"保存历史记录失败: {e}")

    def load_history(self) -> List[Dict]:
        """返回最近的历史记录（按 ``max_history`` 截断）。"""
        return self._read_records(limit=self._limit())

    def save_history(self, history: List[Dict]):
        with self._exclusive():
            self._write_records_locked(history)

    def add_record(self, input_file: str, output_format: str, options: ConvertOptions, output_file: str = ''):
        with self._exclusive():
            history = self._read_records()
            record = {
                'file': str(input_file),
                'format': output_format,
                'output': str(output_file) if output_file else '',
                'options': {k: v for k, v in asdict(options).items() if v is not None},
                'time': datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            }
            history = [h for h in history
                       if isinstance(h, dict)
                       and not (h.get('file') == str(input_file) and h.get('format') == output_format)]
            history.insert(0, record)
            history = history[:self._limit()]
            self._write_records_locked(history)

    def get_recent(self, count: int = 10) -> List[Dict]:
        try:
            limit = max(0, int(count))
        except (TypeError, ValueError):
            limit = 10
        with self._lock:
            return self.load_history()[:limit]

    def delete_record(self, index: int) -> bool:
        with self._exclusive():
            history = self._read_records(limit=self._limit())
            if 0 <= index < len(history):
                history.pop(index)
                self._write_records_locked(history)
                return True
            return False

    def clear_history(self):
        with self._exclusive():
            self._write_records_locked([])

    def set_max_records(self, limit: int) -> int:
        """调整历史保留上限并立即裁剪，返回被删除的条数。

        ``limit`` 会被收敛到 1–1000：设置页只暴露 5–200，但 core 不依赖 UI。
        """
        try:
            value = int(limit)
        except (TypeError, ValueError):
            value = MAX_HISTORY_RECORDS
        self.max_history = max(1, min(1000, value))
        return self.trim()

    def trim(self, limit: Optional[int] = None) -> int:
        """把历史裁剪到 ``limit``（默认当前 ``max_history``）条，返回删除条数。"""
        target = self._clamp_limit(self.max_history if limit is None else limit)
        with self._exclusive():
            history = self._read_records(cap=False)
            removed = max(0, len(history) - target)
            if removed:
                self._write_records_locked(history[:target])
            return removed
