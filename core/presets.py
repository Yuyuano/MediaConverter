"""参数预设方案：保存 / 应用 / 导入 / 导出（GUI 与 TUI 共用）。

设计约定
--------
* 预设文件放在 ``history/presets.json``，与历史记录、更新设置使用同一运行时
  数据目录（程序目录不可写时由 :mod:`core.paths` 自动回落到用户目录）。
* 只保存 :class:`core.options.ConvertOptions` 中已知字段，空值不下发；预设
  记录还带媒体类型与输出格式，方便 UI 应用到对应页面。
* JSON 损坏 / 字段类型异常 / 超过大小或条目上限时回退为空列表或跳过超限项，
  绝不向 UI 抛异常。
* 读-改-写（保存 / 删除 / 导入）在进程内锁 + 跨进程文件锁内完成，多实例 /
  多进程并发保存不会互相覆盖。
* 导入 / 导出是用户通过文件对话框显式选择路径的操作；普通运行仍只写
  ``history/`` 与 ``tmp/``。
"""

import json
import logging
from dataclasses import asdict, fields, is_dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple, cast

from core import paths
from core.atomic import (
    MAX_JSON_FILE_BYTES,
    atomic_write_text,
    file_lock,
    read_json_limited,
)
from core.options import ConvertOptions, sanitize_option_value

logger = logging.getLogger('MediaConverter')

_PRESET_VERSION = 1
_MEDIA_TYPES = ('video', 'image', 'audio')
_MAX_NAME_LENGTH = 64
_OPTION_FIELDS = {item.name for item in fields(ConvertOptions)}

#: 预设库 / 单次导入文件允许的最大条目数（超出部分忽略或计为跳过）
MAX_PRESETS = 500


def presets_path() -> Path:
    """预设文件位置（``history/presets.json``）。"""
    return paths.history_dir() / 'presets.json'


def _clean_name(value: object) -> str:
    """清洗预设名：去空白、限长；空名返回空串。"""
    text = str(value or '').strip()
    return text[:_MAX_NAME_LENGTH]


def _clean_media_type(value: object) -> str:
    text = str(value or '').strip().lower()
    return text if text in _MEDIA_TYPES else 'video'


def _clean_format(value: object) -> str:
    text = str(value or '').strip().lstrip('.').lower()
    return text if text and text.isalnum() and len(text) <= 12 else ''


def options_to_dict(options: object) -> Dict[str, object]:
    """把 ``ConvertOptions`` / dataclass / 字典转成只含已知字段的普通字典。

    与历史记录一致：``None`` 与空串不下发，避免预设文件被无用键撑大。
    所有字段值都经 :func:`core.options.sanitize_option_value` 做类型收敛，
    畸形 JSON 里的字符串 / 浮点 / 非法布尔等不会透传给 UI 控件。
    """
    if is_dataclass(options):
        raw = asdict(cast(Any, options))
    elif isinstance(options, dict):
        raw = dict(options)
    else:
        raw = {}
    cleaned: Dict[str, object] = {}
    for key, value in raw.items():
        if key not in _OPTION_FIELDS or value is None:
            continue
        sanitized = sanitize_option_value(key, value)
        if sanitized is None or sanitized == '':
            continue
        cleaned[key] = sanitized
    return cleaned


def _normalize_preset(raw: object) -> Optional[Dict[str, object]]:
    """校验并规范化一条预设；无效时返回 None。"""
    if not isinstance(raw, dict):
        return None
    name = _clean_name(raw.get('name'))
    if not name:
        return None
    options = raw.get('options')
    if not isinstance(options, dict):
        return None
    return {
        'name': name,
        'media_type': _clean_media_type(raw.get('media_type')),
        'format': _clean_format(raw.get('format')),
        'options': options_to_dict(options),
        'updated': str(raw.get('updated') or ''),
    }


def _read_payload(path: Path) -> Dict[str, object]:
    try:
        raw = read_json_limited(path)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError, TypeError, RecursionError) as exc:
        logger.warning(f"预设文件读取失败，使用空列表: {exc}")
        return {}
    return raw if isinstance(raw, dict) else {}


def load_presets(path: Optional[Path] = None) -> List[Dict[str, object]]:
    """读取全部预设；文件缺失 / 损坏 / 超限时返回空列表或截断后的列表。"""
    target = Path(path) if path is not None else presets_path()
    payload = _read_payload(target)
    raw_list = payload.get('presets')
    if not isinstance(raw_list, list):
        return []
    if len(raw_list) > MAX_PRESETS:
        logger.warning(
            "预设条数异常（%d > %d），仅保留前 %d 条: %s",
            len(raw_list), MAX_PRESETS, MAX_PRESETS, target)
        raw_list = raw_list[:MAX_PRESETS]
    presets: List[Dict[str, object]] = []
    seen = set()
    for raw in raw_list:
        preset = _normalize_preset(raw)
        if preset is None:
            continue
        key = (str(preset['name']).casefold(), preset['media_type'])
        if key in seen:
            continue
        seen.add(key)
        presets.append(preset)
    return presets


def _write_payload(presets: Iterable[Dict[str, object]],
                   path: Optional[Path] = None) -> Path:
    """原子写入预设文件，返回写入路径（调用方负责加文件锁）。

    超过 :data:`MAX_PRESETS` 或 :data:`MAX_JSON_FILE_BYTES` 时丢弃末尾（最旧）
    条目并告警，保证写出的文件仍能被 :func:`load_presets` 读回。
    """
    target = Path(path) if path is not None else presets_path()
    normalized = [
        preset for preset in (_normalize_preset(item) for item in presets)
        if preset is not None
    ]
    if len(normalized) > MAX_PRESETS:
        logger.warning("预设条数超过上限 %d，丢弃末尾 %d 条",
                       MAX_PRESETS, len(normalized) - MAX_PRESETS)
        normalized = normalized[:MAX_PRESETS]
    payload = json.dumps(
        {'version': _PRESET_VERSION, 'presets': normalized},
        ensure_ascii=False, indent=2)
    while (normalized
           and len(payload.encode('utf-8')) > MAX_JSON_FILE_BYTES):
        dropped = normalized.pop()
        logger.warning("预设文件超过 %d 字节上限，丢弃预设: %s",
                       MAX_JSON_FILE_BYTES, dropped.get('name', ''))
        payload = json.dumps(
            {'version': _PRESET_VERSION, 'presets': normalized},
            ensure_ascii=False, indent=2)
    atomic_write_text(target, payload)
    return target


def presets_for(media_type: str, presets: Optional[List[Dict[str, object]]] = None,
                path: Optional[Path] = None) -> List[Dict[str, object]]:
    """按媒体类型筛选预设（未知类型按 video 处理）。"""
    wanted = _clean_media_type(media_type)
    source = presets if presets is not None else load_presets(path)
    return [item for item in source if item.get('media_type') == wanted]


def find_preset(name: str, media_type: Optional[str] = None,
                presets: Optional[List[Dict[str, object]]] = None,
                path: Optional[Path] = None) -> Optional[Dict[str, object]]:
    """按名称查找预设（大小写不敏感；可限定媒体类型）。"""
    wanted_name = _clean_name(name).casefold()
    if not wanted_name:
        return None
    wanted_type = _clean_media_type(media_type) if media_type else ''
    for item in (presets if presets is not None else load_presets(path)):
        if str(item.get('name', '')).casefold() != wanted_name:
            continue
        if wanted_type and item.get('media_type') != wanted_type:
            continue
        return item
    return None


def save_preset(name: str, media_type: str, options: object,
                output_format: str = '', path: Optional[Path] = None) -> Dict[str, object]:
    """新增或覆盖同名预设，返回保存后的记录（读-改-写在文件锁内完成）。

    Raises:
        ValueError: 预设名为空
        OSError: 锁文件无法创建 / 等待锁超时 / 写入失败
    """
    cleaned_name = _clean_name(name)
    if not cleaned_name:
        raise ValueError('预设名不能为空')
    target = Path(path) if path is not None else presets_path()
    record: Dict[str, object] = {
        'name': cleaned_name,
        'media_type': _clean_media_type(media_type),
        'format': _clean_format(output_format),
        'options': options_to_dict(options),
        'updated': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
    }
    with file_lock(target):
        presets = load_presets(target)
        replaced = False
        for index, item in enumerate(presets):
            if (str(item.get('name', '')).casefold() == cleaned_name.casefold()
                    and item.get('media_type') == record['media_type']):
                presets[index] = record
                replaced = True
                break
        if not replaced:
            presets.insert(0, record)
        _write_payload(presets, target)
    return record


def delete_preset(name: str, media_type: Optional[str] = None,
                  path: Optional[Path] = None) -> bool:
    """删除指定预设；返回是否真的删除了记录（读-改-写在文件锁内完成）。"""
    target = Path(path) if path is not None else presets_path()
    wanted_name = _clean_name(name).casefold()
    wanted_type = _clean_media_type(media_type) if media_type else ''
    with file_lock(target):
        presets = load_presets(target)
        kept = [
            item for item in presets
            if not (
                str(item.get('name', '')).casefold() == wanted_name
                and (not wanted_type or item.get('media_type') == wanted_type)
            )
        ]
        if len(kept) == len(presets):
            return False
        _write_payload(kept, target)
    return True


def export_presets(dest: Path, presets: Optional[List[Dict[str, object]]] = None,
                   path: Optional[Path] = None) -> Path:
    """导出预设到用户选择的 JSON 文件，返回目标路径。

    导出是整份写入（无读-改-写），由原子写保证不会写出半截文件；不在用户目标
    目录旁创建 ``.lock`` 文件，避免在桌面 / 文档目录留下隐藏残留。
    """
    target = Path(dest)
    source = presets if presets is not None else load_presets(path)
    _write_payload(source, target)
    return target


def import_presets(src: Path, path: Optional[Path] = None) -> Tuple[int, int]:
    """从 JSON 文件导入预设并合并到当前库。

    接受 ``{"presets": [...]}`` 或裸数组；同名（同媒体类型）预设以导入文件
    为准。返回 ``(导入条数, 跳过条数)``。源文件超过 4 MiB、含 ``NaN`` /
    ``Infinity``、嵌套过深或条目超过 :data:`MAX_PRESETS` 时拒绝或跳过超限项。

    Raises:
        ValueError: 源文件无法读取 / 格式非法
    """
    source = Path(src)
    try:
        raw = read_json_limited(source)
    except (OSError, ValueError, TypeError, RecursionError) as exc:
        raise ValueError(f'无法读取预设文件：{exc}') from exc
    if isinstance(raw, dict):
        raw_list = raw.get('presets')
    else:
        raw_list = raw
    if not isinstance(raw_list, list):
        raise ValueError('预设文件格式不正确')

    skipped = 0
    if len(raw_list) > MAX_PRESETS:
        skipped += len(raw_list) - MAX_PRESETS
        logger.warning("导入预设条数超过上限 %d，超出部分跳过: %d",
                       MAX_PRESETS, len(raw_list) - MAX_PRESETS)
        raw_list = raw_list[:MAX_PRESETS]

    target = Path(path) if path is not None else presets_path()
    imported = 0
    with file_lock(target):
        current = load_presets(target)
        index = {
            (str(item.get('name', '')).casefold(), item.get('media_type')): i
            for i, item in enumerate(current)
        }
        for raw_item in raw_list:
            preset = _normalize_preset(raw_item)
            if preset is None:
                skipped += 1
                continue
            key = (str(preset['name']).casefold(), preset['media_type'])
            existing = index.get(key)
            if existing is None:
                if len(current) >= MAX_PRESETS:
                    skipped += 1
                    continue
                index[key] = len(current)
                current.append(preset)
            else:
                current[existing] = preset
            imported += 1
        _write_payload(current, target)
    return imported, skipped
