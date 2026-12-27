#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""生成带 SHA256 哈希的依赖锁文件 ``requirements.lock``（供 CI 用 ``--require-hashes`` 安装）。

背景：``requirements.txt`` / ``requirements-dev.txt`` 只钉了直接依赖的版本，传递依赖
（``PyQt6-Qt6``、``PyQt6_sip``、``rich``、``packaging`` 等）既不锁版本也不校验哈希；
PyPI 上游被投毒或依赖漂移时，CI 会无感知地把未经校验的代码打进 PyInstaller 产物。

做法（与 pip-tools ``--generate-hashes`` 等价，但不引入额外工具依赖）：

1. 用 ``pip install --dry-run --report`` 解析 ``requirements-dev.txt``（含 ``-r
   requirements.txt``）在 Python 3.12 下的完整依赖闭包（直接 + 传递依赖，精确版本）；
2. 对闭包里的每个 ``name==version`` 查询 PyPI JSON API（``/pypi/<name>/<version>/json``），
   取该版本**全部已发布文件**（各平台 wheel + sdist）的 ``digests.sha256``，逐条写成
   ``--hash=sha256:...``；于是锁文件在 Windows / Linux / macOS 上都能通过
   ``--require-hashes`` 校验（pip 只校验它实际选中的那个文件）；
3. 仅在 ``sys_platform`` 条件下列出的依赖（如 pyinstaller 的 ``pefile`` /
   ``pywin32-ctypes`` 只在 win32 需要）在锁文件里带 ``; sys_platform == "win32"``
   环境标记，Linux / macOS 不会白装 Windows 专属包；生成脚本在非 Windows 主机上也会
   通过二次解析把这类跨平台依赖补全；
4. 输出稳定排序的 ``requirements.lock``，可重复生成。

用法::

    # 生成/刷新锁文件（建议在 Windows 上运行；--prefer-installed 会尽量沿用当前 .venv
    # 里已经跑过全量测试的传递依赖版本，减少本地与 CI 的版本差）
    python scripts/gen_requirements_lock.py --prefer-installed

    # 只校验仓库里的 requirements.lock 是否与当前解析结果一致（不写文件；需网络）
    python scripts/gen_requirements_lock.py --check

    # 离线校验：requirements 直接依赖 pin 是否都已在锁文件里且版本/清单一致（不联网、不调 pip）
    python scripts/gen_requirements_lock.py --check-direct

    # 生成后再用 pip --require-hashes 预演安装（校验锁文件结构；需网络）
    python scripts/gen_requirements_lock.py --prefer-installed --verify

维护约定：
- 升级 ``requirements.txt`` / ``requirements-dev.txt`` 后必须重新生成本文件并提交；
- 锁文件头部写入确定性的直接依赖清单注释（``# 直接依赖清单（--check-direct 校验）:``），
  ``--check-direct`` 同时比对直接 pin 版本与清单集合，覆盖「新增 / 升级 / 删除直接依赖」三种漂移；
- CI 在安装依赖前运行 ``--check-direct`` 离线门禁，并跑 ``tests/test_review_build.py``
  的离线一致性用例 —— Dependabot 只改 requirements*.txt 而不更新 lock 会直接失败；
- CI 用 ``python -m pip install --require-hashes -r requirements.lock`` 安装；
  本地开发仍可 ``pip install -r requirements.txt`` / ``-r requirements-dev.txt``；
- 锁文件里的哈希来自 PyPI 的 HTTPS 响应（与 pip-tools 相同的信息源）；如需更强保证，
  可把 ``--verify`` 接到人工发版步骤中，用 ``pip download`` 复核。
"""

import argparse
import importlib.metadata
import json
import re
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Set, Tuple

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_REQUIREMENTS = PROJECT_ROOT / 'requirements-dev.txt'
DEFAULT_OUTPUT = PROJECT_ROOT / 'requirements.lock'
PYPI_JSON_URL = 'https://pypi.org/pypi/{name}/{version}/json'
USER_AGENT = 'MediaConverter-gen-requirements-lock/1.0'
PIP_TIMEOUT_SECONDS = 900
HTTP_TIMEOUT_SECONDS = 90

_HEX64 = re.compile(r'^[0-9a-f]{64}$')
_REQ_NAME = re.compile(r'^\s*([A-Za-z0-9][A-Za-z0-9._-]*)')
_PIN_LINE = re.compile(
    r'^([A-Za-z0-9][A-Za-z0-9._-]*)\s*==\s*([A-Za-z0-9][A-Za-z0-9._+!-]*)(?:\s*;\s*(.*))?$')
_LOCK_LINE = re.compile(
    r'^([A-Za-z0-9][A-Za-z0-9._-]*)==([^\s;]+)(?:\s*;\s*(.*))?$')
_MARKER_QUOTES = str.maketrans({"'": '"'})
DIRECT_MANIFEST_PREFIX = '# 直接依赖清单（--check-direct 校验）: '


class LockError(RuntimeError):
    """锁文件生成过程中的可读错误（网络 / pip / PyPI 数据异常）。"""


def normalize_name(name: str) -> str:
    """按 PEP 503 规范化包名（比较 / 去重用）。"""
    return re.sub(r'[-_.]+', '-', name).lower()


def parse_requirement_line(line: str) -> Optional[Tuple[str, str]]:
    """解析 requirements 文件的一行，返回 (包名, 环境标记)；注释 / 空行 / 选项行返回 None。

    Args:
        line: requirements 文件中的一行（不含换行）

    Returns:
        Optional[Tuple[str, str]]: (规范化前的包名, 环境标记或空串)；非依赖行返回 None
    """
    text = line.split('#', 1)[0].strip()
    if not text or text.startswith('-'):
        return None
    marker = ''
    if ';' in text:
        text, marker = text.split(';', 1)
        marker = marker.strip()
    match = _REQ_NAME.match(text)
    if not match:
        return None
    return match.group(1), marker


def collect_direct_requirements(requirements_file: Path, seen: Optional[Set[Path]] = None) -> List[Tuple[str, str]]:
    """收集 requirements 文件（含 ``-r`` 递归）里的直接依赖。

    Args:
        requirements_file: 入口 requirements 文件
        seen: 已访问文件集合（防止循环 include）

    Returns:
        List[Tuple[str, str]]: (包名, 环境标记) 列表
    """
    seen = seen or set()
    path = requirements_file.resolve()
    if path in seen or not path.is_file():
        return []
    seen.add(path)
    entries: List[Tuple[str, str]] = []
    for raw in path.read_text(encoding='utf-8').splitlines():
        stripped = raw.strip()
        if stripped.startswith(('-r ', '--requirement ')):
            nested = stripped.split(maxsplit=1)[1].strip()
            entries.extend(collect_direct_requirements(path.parent / nested, seen))
            continue
        parsed = parse_requirement_line(raw)
        if parsed is not None:
            entries.append(parsed)
    return entries


def _normalize_marker(marker: str) -> str:
    """规范化环境标记（压缩空白、单引号转双引号），供清单比对稳定。"""
    return ' '.join(marker.split()).translate(_MARKER_QUOTES)


def collect_direct_pin_entries(requirements_file: Path,
                               seen: Optional[Set[Path]] = None) -> List[Tuple[str, str, str]]:
    """收集 requirements 文件（含 ``-r`` 递归）里的直接依赖 ``(包名, 版本, 环境标记)``。

    Raises:
        LockError: 直接依赖没有使用 ``==`` 精确版本（无法与锁文件逐版本比对）
    """
    seen = seen or set()
    path = requirements_file.resolve()
    if path in seen or not path.is_file():
        return []
    seen.add(path)
    pins: List[Tuple[str, str, str]] = []
    for raw in path.read_text(encoding='utf-8').splitlines():
        text = raw.split('#', 1)[0].strip()
        if not text:
            continue
        if text.startswith(('-r ', '--requirement ')):
            nested = text.split(maxsplit=1)[1].strip()
            pins.extend(collect_direct_pin_entries(path.parent / nested, seen))
            continue
        if text.startswith('-'):
            continue
        match = _PIN_LINE.match(text)
        if not match:
            raise LockError(
                f'{path.name} 的直接依赖必须使用 name==version 精确 pin: {text}')
        pins.append((match.group(1), match.group(2),
                     _normalize_marker(match.group(3) or '')))
    return pins


def collect_direct_pins(requirements_file: Path,
                        seen: Optional[Set[Path]] = None) -> List[Tuple[str, str]]:
    """收集 requirements 文件（含 ``-r`` 递归）里的直接依赖 ``name==version`` pin。"""
    return [(name, version) for name, version, _marker
            in collect_direct_pin_entries(requirements_file, seen)]


def format_direct_manifest(pins: Sequence[Tuple[str, str, str]]) -> str:
    """把直接依赖 pin 序列化为确定性的 JSON 清单（写入锁文件头部注释）。"""
    rows = sorted(
        ((normalize_name(name), version, _normalize_marker(marker))
         for name, version, marker in pins),
        key=lambda row: (row[0], row[1], row[2]))
    return json.dumps(rows, ensure_ascii=False, separators=(',', ':'))


def parse_direct_manifest(lock_text: str) -> Optional[List[Tuple[str, str, str]]]:
    """解析锁文件头部的直接依赖清单；旧格式锁文件没有该行时返回 ``None``。

    Raises:
        LockError: 清单行存在但 JSON / 条目结构损坏
    """
    for raw in lock_text.splitlines():
        if not raw.startswith(DIRECT_MANIFEST_PREFIX):
            continue
        payload = raw[len(DIRECT_MANIFEST_PREFIX):].strip()
        try:
            data = json.loads(payload)
        except ValueError as exc:
            raise LockError(f'锁文件直接依赖清单损坏: {exc}') from exc
        if not isinstance(data, list):
            raise LockError('锁文件直接依赖清单格式无效')
        records: List[Tuple[str, str, str]] = []
        for item in data:
            if (not isinstance(item, list) or len(item) != 3
                    or not all(isinstance(part, str) for part in item)):
                raise LockError('锁文件直接依赖清单条目格式无效')
            name, version, marker = item
            records.append((normalize_name(name), version, _normalize_marker(marker)))
        return records
    return None


def parse_lock_entries(lock_text: str) -> Dict[str, Tuple[str, str]]:
    """解析锁文件里的 ``name==version`` 条目。

    Returns:
        Dict[str, Tuple[str, str]]: {规范化包名: (版本, 环境标记)}

    Raises:
        LockError: 同一包出现冲突版本
    """
    entries: Dict[str, Tuple[str, str]] = {}
    for raw in lock_text.splitlines():
        line = raw.strip()
        if not line or line.startswith('#') or line.startswith('--hash='):
            continue
        if line.endswith('\\'):
            line = line[:-1].strip()
        match = _LOCK_LINE.match(line)
        if not match:
            continue
        name, version = match.group(1), match.group(2)
        marker = (match.group(3) or '').strip()
        key = normalize_name(name)
        existing = entries.get(key)
        if existing is not None and existing[0] != version:
            raise LockError(
                f'锁文件里 {name} 出现冲突版本: {existing[0]} / {version}')
        entries[key] = (version, marker)
    return entries


def check_lock_matches_direct_pins(requirements_file: Path, lock_file: Path) -> None:
    """离线校验锁文件包含每个直接依赖且版本 / 直接依赖清单与 requirements 一致。

    不联网、不调用 pip：Dependabot 改了 ``requirements*.txt``（升级、新增或删除
    直接依赖）却没重新生成 ``requirements.lock`` 时立即失败，避免「CI 绿但实际
    装的还是旧版本 / 已移除的包」。

    Raises:
        LockError: 锁文件缺失 / 缺少直接依赖清单 / 直接依赖未精确 pin /
            直接依赖缺失、版本不一致或清单集合漂移
    """
    if not lock_file.is_file():
        raise LockError(f'锁文件不存在: {lock_file}')
    pin_entries = collect_direct_pin_entries(requirements_file)
    if not pin_entries:
        raise LockError(f'未找到直接依赖: {requirements_file}')
    lock_text = lock_file.read_text(encoding='utf-8')
    entries = parse_lock_entries(lock_text)
    manifest = parse_direct_manifest(lock_text)
    if manifest is None:
        raise LockError(
            f'{lock_file.name} 缺少直接依赖清单（旧格式锁文件），请运行 '
            'python scripts/gen_requirements_lock.py --prefer-installed '
            '重新生成并提交')
    problems: List[str] = []
    direct_by_name: Dict[str, Tuple[str, str, str]] = {}
    for name, version, marker in pin_entries:
        norm = normalize_name(name)
        existing_pin = direct_by_name.get(norm)
        if existing_pin is not None:
            if existing_pin[1] != version or existing_pin[2] != marker:
                problems.append(
                    f'{name} 在 requirements 中出现冲突声明: '
                    f'{existing_pin[1]} / {version}')
            continue
        direct_by_name[norm] = (name, version, marker)
        entry = entries.get(norm)
        if entry is None:
            problems.append(f'{name}=={version} 未出现在 {lock_file.name}')
        elif entry[0] != version:
            problems.append(f'{name} 声明 {version}，{lock_file.name} 为 {entry[0]}')
    manifest_by_name: Dict[str, Tuple[str, str]] = {}
    for name, version, marker in manifest:
        manifest_by_name[name] = (version, marker)
    for norm, (name, version, marker) in direct_by_name.items():
        recorded = manifest_by_name.get(norm)
        if recorded is None:
            problems.append(
                f'{name}=={version} 未记录在 {lock_file.name} 的直接依赖清单中')
            continue
        if recorded[0] != version or recorded[1] != marker:
            marker_text = f'; {marker}' if marker else ''
            recorded_marker = f'; {recorded[1]}' if recorded[1] else ''
            problems.append(
                f'{name}=={version}{marker_text} 与 {lock_file.name} 直接依赖清单不一致'
                f'（清单为 {recorded[0]}{recorded_marker}）')
    for norm, (version, _marker) in manifest_by_name.items():
        if norm not in direct_by_name:
            problems.append(
                f'{lock_file.name} 直接依赖清单仍包含已移除的 {norm}=={version}')
    if problems:
        raise LockError(
            'requirements 与锁文件不一致，请运行 '
            'python scripts/gen_requirements_lock.py --prefer-installed '
            '重新生成并提交:\n  ' + '\n  '.join(problems))


def _pip_env() -> Dict[str, str]:
    """子进程 pip 的环境：UTF-8 + 关闭版本检查。"""
    import os

    env = dict(os.environ)
    env.setdefault('PYTHONUTF8', '1')
    env.setdefault('PYTHONIOENCODING', 'utf-8')
    env['PIP_DISABLE_PIP_VERSION_CHECK'] = '1'
    return env


def resolve_closure(
    requirements_file: Path,
    extra_names: Sequence[str] = (),
    constraints: Optional[Dict[str, str]] = None,
) -> List[Dict]:
    """调用 pip 解析完整依赖闭包（不安装任何东西）。

    Args:
        requirements_file: 入口 requirements 文件
        extra_names: 追加解析的包名（跨平台专属依赖补全用）
        constraints: {规范化包名: 版本}；非空时写临时 constraints 文件传给 pip

    Returns:
        List[Dict]: pip ``--report`` 里的 ``install`` 列表（每项含 metadata / download_info）

    Raises:
        LockError: pip 解析失败
    """
    with tempfile.TemporaryDirectory(prefix='mc-req-lock-') as tmp:
        tmp_dir = Path(tmp)
        report_path = tmp_dir / 'report.json'
        cmd = [
            sys.executable, '-m', 'pip', 'install',
            '--dry-run', '--ignore-installed', '--disable-pip-version-check',
            '--report', str(report_path), '-r', str(requirements_file),
        ]
        if constraints:
            constraint_file = tmp_dir / 'constraints.txt'
            constraint_file.write_text(
                ''.join(f'{name}=={version}\n' for name, version in sorted(constraints.items())),
                encoding='utf-8')
            cmd += ['-c', str(constraint_file)]
        cmd += list(extra_names)
        result = subprocess.run(
            cmd, cwd=str(PROJECT_ROOT), env=_pip_env(),
            capture_output=True, text=True, encoding='utf-8', errors='replace',
            timeout=PIP_TIMEOUT_SECONDS,
        )
        if result.returncode != 0:
            tail = '\n'.join(((result.stdout or '') + (result.stderr or '')).strip().splitlines()[-25:])
            raise LockError(f'pip 解析依赖失败（退出码 {result.returncode}）:\n{tail}')
        try:
            data = json.loads(report_path.read_text(encoding='utf-8'))
        except (OSError, ValueError) as exc:
            raise LockError(f'读取 pip --report 失败: {exc}') from exc
    install = data.get('install')
    if not isinstance(install, list):
        raise LockError('pip --report 输出缺少 install 列表')
    return install


def _entries_by_name(install: Sequence[Dict]) -> Dict[str, Dict]:
    """把 pip report 的 install 列表按规范化包名建索引。"""
    entries: Dict[str, Dict] = {}
    for item in install:
        metadata = item.get('metadata') or {}
        name = str(metadata.get('name') or '').strip()
        if not name:
            continue
        entries[normalize_name(name)] = item
    return entries


def _incoming_markers(entries: Dict[str, Dict]) -> Dict[str, Set[str]]:
    """汇总每个包在依赖图里被引用时的环境标记集合（忽略 extra 标记）。

    Returns:
        Dict[str, Set[str]]: {规范化包名: {'', 'sys_platform == "win32"', ...}}
    """
    incoming: Dict[str, Set[str]] = {}
    for item in entries.values():
        metadata = item.get('metadata') or {}
        for raw in metadata.get('requires_dist') or []:
            text = str(raw)
            marker = ''
            if ';' in text:
                text, marker = text.split(';', 1)
                marker = marker.strip()
                if 'extra' in marker:
                    continue
            match = _REQ_NAME.match(text)
            if not match:
                continue
            target = normalize_name(match.group(1))
            incoming.setdefault(target, set()).add(marker.translate(_MARKER_QUOTES))
    return incoming


def _marker_for(name: str, direct: Set[str], incoming: Dict[str, Set[str]]) -> str:
    """推导锁文件条目应带的环境标记（仅处理 sys_platform 条件；其余保持无条件）。"""
    if name in direct:
        return ''
    markers = incoming.get(name, set())
    if not markers or '' in markers:
        return ''
    if all(marker.startswith('sys_platform') for marker in markers):
        return ' or '.join(sorted(markers))
    return ''


def _platform_only_extras(entries: Dict[str, Dict], direct: Set[str]) -> Dict[str, str]:
    """找出当前平台解析不到、但被 ``sys_platform`` 条件引用的依赖（补全跨平台闭包）。

    Returns:
        Dict[str, str]: {规范化包名: 依赖图里声明的环境标记}
    """
    incoming = _incoming_markers(entries)
    extras: Dict[str, str] = {}
    for target, markers in incoming.items():
        if target in entries or target in direct:
            continue
        if not markers or '' in markers:
            continue
        if all(marker.startswith('sys_platform') for marker in markers):
            extras[target] = ' or '.join(sorted(markers))
    return extras


def _installed_versions(names: Sequence[str]) -> Dict[str, str]:
    """读取当前 Python 环境里已安装的版本（--prefer-installed 用）。"""
    versions: Dict[str, str] = {}
    for name in names:
        try:
            version = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            continue
        versions[normalize_name(name)] = version
    return versions


def build_closure(
    requirements_file: Path,
    direct: Set[str],
    prefer_installed: bool = False,
) -> Tuple[Dict[str, Dict], Dict[str, str]]:
    """解析完整闭包（含跨平台专属依赖），返回 (条目, 环境标记)。

    Args:
        requirements_file: 入口 requirements 文件
        direct: 直接依赖的规范化包名集合
        prefer_installed: 是否用当前环境已安装版本约束传递依赖

    Returns:
        Tuple[Dict[str, Dict], Dict[str, str]]: ({规范化包名: report 条目}, {规范化包名: 标记})
    """
    install = resolve_closure(requirements_file)
    entries = _entries_by_name(install)
    extras = _platform_only_extras(entries, direct)
    extra_names = sorted(extras)

    constraints: Optional[Dict[str, str]] = None
    if prefer_installed:
        installed = _installed_versions(list(entries) + extra_names)
        if installed:
            constraints = installed

    if extra_names or constraints:
        install = resolve_closure(requirements_file, extra_names=extra_names, constraints=constraints)
        entries = _entries_by_name(install)
        # 二次解析后可能还有更深一层的跨平台依赖，循环补全（最多 3 轮）
        for _ in range(3):
            more = _platform_only_extras(entries, direct)
            missing = sorted(name for name in more if name not in entries)
            if not missing:
                break
            install = resolve_closure(requirements_file, extra_names=extra_names + missing,
                                      constraints=constraints)
            entries = _entries_by_name(install)

    incoming = _incoming_markers(entries)
    markers = {name: _marker_for(name, direct, incoming) for name in entries}
    return entries, markers


def fetch_pypi_hashes(name: str, version: str) -> List[str]:
    """从 PyPI JSON API 取该版本全部已发布文件的 SHA256（去重排序）。

    Args:
        name: 包名（任意规范化形式）
        version: 精确版本

    Returns:
        List[str]: 64 位小写 SHA256 列表

    Raises:
        LockError: 网络失败 / 该版本不存在 / 缺少合法哈希
    """
    url = PYPI_JSON_URL.format(name=name, version=version)
    request = urllib.request.Request(url, headers={'User-Agent': USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=HTTP_TIMEOUT_SECONDS) as response:
            payload = json.loads(response.read().decode('utf-8'))
    except (OSError, urllib.error.URLError, ValueError) as exc:
        raise LockError(f'查询 PyPI 失败: {name}=={version} ({url}): {exc}') from exc
    files = payload.get('urls') or []
    hashes: Set[str] = set()
    for item in files:
        digest = str(((item.get('digests') or {}).get('sha256') or '')).lower()
        if _HEX64.match(digest):
            hashes.add(digest)
    if not hashes:
        raise LockError(f'PyPI 上没有 {name}=={version} 的可用 SHA256 哈希')
    return sorted(hashes)


def _render_entry(name: str, version: str, marker: str, hashes: Sequence[str]) -> str:
    """渲染单个锁文件条目（多行 ``--hash`` 续行）。"""
    spec = f'{name}=={version}' + (f'; {marker}' if marker else '')
    lines = [f'{spec} \\']
    for index, digest in enumerate(hashes):
        suffix = ' \\' if index < len(hashes) - 1 else ''
        lines.append(f'    --hash=sha256:{digest}{suffix}')
    return '\n'.join(lines)


def render_lock(requirements_file: Path, entries: Dict[str, Dict], markers: Dict[str, str]) -> str:
    """生成 requirements.lock 文本。"""
    pinned: List[Tuple[str, str, str, List[str]]] = []
    for norm_name, item in entries.items():
        metadata = item.get('metadata') or {}
        name = str(metadata.get('name') or norm_name)
        version = str(metadata.get('version') or '')
        if not version:
            raise LockError(f'{name} 缺少版本号')
        hashes = fetch_pypi_hashes(name, version)
        pinned.append((norm_name, name, version, hashes))
    pinned.sort(key=lambda row: row[0])

    manifest = format_direct_manifest(collect_direct_pin_entries(requirements_file))
    lines = [
        '# 本文件由 scripts/gen_requirements_lock.py 自动生成，请勿手工修改。',
        '# 重新生成（升级 / 新增 / 删除 requirements*.txt 直接依赖后必须执行并提交）：',
        '#   python scripts/gen_requirements_lock.py --prefer-installed',
        f'# 来源：{requirements_file.name}（含 -r 引用的 requirements.txt）；Python 3.12；完整直接 + 传递依赖',
        '# 哈希来源：PyPI JSON API 中每个版本的全部已发布文件（各平台 wheel + sdist），',
        '#           pip 在 --require-hashes 模式下只校验它实际选中的那个文件。',
        '# CI 安装（强制校验哈希）：python -m pip install --require-hashes -r requirements.lock',
        '# 本地开发仍可：python -m pip install -r requirements-dev.txt（不强制哈希）',
        f'{DIRECT_MANIFEST_PREFIX}{manifest}',
        '',
    ]
    for _norm_name, name, version, hashes in pinned:
        lines.append(_render_entry(name, version, markers.get(_norm_name, ''), hashes))
        lines.append('')
    lines.append(f'# 共 {len(pinned)} 个包，'
                 f'{sum(len(row[3]) for row in pinned)} 条哈希。')
    return '\n'.join(lines) + '\n'


def verify_with_pip(lock_file: Path) -> None:
    """用 ``pip install --dry-run --require-hashes`` 校验锁文件结构（需网络）。"""
    cmd = [
        sys.executable, '-m', 'pip', 'install', '--dry-run', '--ignore-installed',
        '--disable-pip-version-check', '--require-hashes', '-r', str(lock_file),
    ]
    result = subprocess.run(
        cmd, cwd=str(PROJECT_ROOT), env=_pip_env(),
        capture_output=True, text=True, encoding='utf-8', errors='replace',
        timeout=PIP_TIMEOUT_SECONDS,
    )
    if result.returncode != 0:
        tail = '\n'.join(((result.stdout or '') + (result.stderr or '')).strip().splitlines()[-25:])
        raise LockError(f'--require-hashes 预演安装失败:\n{tail}')


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog='gen_requirements_lock.py',
        description='生成带 SHA256 哈希的 requirements.lock（CI 用 --require-hashes 安装）',
    )
    parser.add_argument('--requirements', default=str(DEFAULT_REQUIREMENTS),
                        help='入口 requirements 文件（默认 requirements-dev.txt）')
    parser.add_argument('--output', default=str(DEFAULT_OUTPUT),
                        help='锁文件输出路径（默认 requirements.lock）')
    parser.add_argument('--prefer-installed', action='store_true',
                        help='尽量沿用当前环境已安装的传递依赖版本（减少本地/CI 漂移）')
    parser.add_argument('--check', action='store_true',
                        help='只比较生成结果与现有锁文件是否一致（不写文件）')
    parser.add_argument('--check-direct', action='store_true',
                        help='离线校验 requirements 直接依赖 pin 与锁文件版本 / 清单一致（不联网）')
    parser.add_argument('--verify', action='store_true',
                        help='生成后用 pip --require-hashes --dry-run 校验锁文件')
    return parser.parse_args(argv)


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = parse_args(argv)
    requirements = Path(args.requirements)
    output = Path(args.output)
    if not requirements.is_file():
        print(f'[!] 找不到 requirements 文件: {requirements}')
        return 2
    if args.check_direct:
        try:
            check_lock_matches_direct_pins(requirements, output)
        except LockError as exc:
            print(f'[!] {exc}')
            return 1
        print(f'[+] {output.name} 与 {requirements.name} 的直接依赖 pin / 清单一致（离线校验）')
        return 0
    direct = {normalize_name(name) for name, _marker in collect_direct_requirements(requirements)}
    try:
        entries, markers = build_closure(requirements, direct, prefer_installed=args.prefer_installed)
        content = render_lock(requirements, entries, markers)
    except LockError as exc:
        print(f'[!] {exc}')
        return 1

    if args.check:
        if not output.is_file():
            print(f'[!] 锁文件不存在: {output}')
            return 1
        if output.read_text(encoding='utf-8') != content:
            print(f'[!] {output.name} 与当前解析结果不一致，请重新生成并提交')
            return 1
        print(f'[+] {output.name} 与当前解析结果一致')
        return 0

    output.write_text(content, encoding='utf-8', newline='\n')
    package_count = len(entries)
    hash_count = sum(1 for line in content.splitlines() if '--hash=sha256:' in line)
    print(f'[+] 已生成 {output}: {package_count} 个包 / {hash_count} 条哈希')
    if args.verify:
        try:
            verify_with_pip(output)
        except LockError as exc:
            print(f'[!] {exc}')
            return 1
        print('[+] pip --require-hashes 预演安装校验通过')
    return 0


if __name__ == '__main__':
    sys.exit(main())
