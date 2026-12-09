import json
import threading
import logging
from dataclasses import asdict
from datetime import datetime
from typing import Optional, List, Dict

from .atomic import atomic_write_text
from .options import ConvertOptions
from .constants import MAX_HISTORY_RECORDS
from .paths import history_dir as runtime_history_dir

logger = logging.getLogger('MediaConverter')


class HistoryManager:
    """转换历史记录管理器"""

    # 多个 ConvertPage / 批量线程各自持有 HistoryManager 实例；文件级读改写
    # 必须跨实例串行，否则并发 add_record 会互相覆盖。
    _write_lock = threading.Lock()

    def __init__(self):
        # 统一走 core.paths：程序目录不可写时（只读安装）自动回落用户数据目录
        self.history_dir = runtime_history_dir()
        self.history_file = self.history_dir / "history.json"
        self.max_history = MAX_HISTORY_RECORDS
        self._lock = threading.Lock()

    def _ensure_dir(self):
        self.history_dir.mkdir(parents=True, exist_ok=True)

    def load_history(self) -> List[Dict]:
        if not self.history_file.exists():
            return []
        try:
            with open(self.history_file, 'r', encoding='utf-8') as f:
                data = json.load(f)
            if not isinstance(data, dict) or not isinstance(data.get('recent'), list):
                logger.warning(f"历史记录结构异常，已重置: {self.history_file}")
                return []
            # 元素类型也要校验：{"recent": ["x"]} 这类"合法 JSON、非法结构"会让
            # 后续 add_record 在 h.get(...) 处抛 AttributeError，导致每次转换都失败。
            return [item for item in data.get('recent', []) if isinstance(item, dict)]
        except (json.JSONDecodeError, OSError, KeyError, AttributeError) as e:
            logger.warning(f"加载历史记录失败: {e}")
            return []

    def save_history(self, history: List[Dict]):
        self._ensure_dir()
        payload = json.dumps({'recent': history}, ensure_ascii=False, indent=2)
        try:
            atomic_write_text(self.history_file, payload)
        except OSError as e:
            logger.error(f"保存历史记录失败: {e}")

    def add_record(self, input_file: str, output_format: str, options: ConvertOptions, output_file: str = ''):
        with self._write_lock:
            with self._lock:
                history = self.load_history()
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
                history = history[:self.max_history]
                self.save_history(history)

    def get_recent(self, count: int = 10) -> List[Dict]:
        with self._lock:
            return self.load_history()[:count]

    def delete_record(self, index: int) -> bool:
        with self._write_lock:
            with self._lock:
                history = self.load_history()
                if 0 <= index < len(history):
                    history.pop(index)
                    self.save_history(history)
                    return True
                return False

    def clear_history(self):
        with self._write_lock:
            with self._lock:
                self.save_history([])
