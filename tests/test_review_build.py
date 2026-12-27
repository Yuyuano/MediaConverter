#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""构建 / 发布 / 供应链修复回归（审查报告 P1 构建 8 条 + P2 构建 12 条）。

覆盖：
- ci.yml / release.yml 的最小权限、Actions 40 位 SHA 钉版本、无可信插值进 run、
  依赖哈希安装、日志不上传、appimagetool / runtime 固定版本、choco / pip 钉版本、
  可选签名 secrets 接线；
- build.py：zip-slip 修复、FFmpeg/libmpv 打包白名单、交互 EOFError；
- pack_release.py：--dist 项目内约束、原子覆盖、OSError 处理；
- build_installer.py：ISCC 超时 / 异常保护、条件签名参数与脱敏；
- installer/common.iss：卸载清理 {app}\\tmp、可选 SignTool 块、BOM；
- packaging/：appimagetool + runtime 固定版本 + SHA256、macOS 由内到外签名 / 公证、
  usage 去掉 APP_VERSION 环境变量覆盖；
- main.py：异常钩子先于日志、日志回退、INFO/DEBUG 开关、弹窗去重限频、自检开关语义；
- scripts/：数据根隔离、probe_edit 参数化 / 字体探测 / mkdir、requirements.lock 生成器；
- .gitignore 覆盖 undefined/ 与 .pi/。
"""

import contextlib
import hashlib
import importlib.util
import io
import logging
import logging.handlers
import os
import plistlib
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

import build  # noqa: E402
import build_installer  # noqa: E402
import core.platform_compat as pc  # noqa: E402
import main as app_main  # noqa: E402
import pack_release  # noqa: E402

WORKFLOWS = ROOT / '.github' / 'workflows'
CI_YML = WORKFLOWS / 'ci.yml'
RELEASE_YML = WORKFLOWS / 'release.yml'


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


fetch_appimagetool = _load_module(
    'fetch_appimagetool', ROOT / 'packaging' / 'linux' / 'fetch_appimagetool.py')
gen_lock = _load_module(
    'gen_requirements_lock', ROOT / 'scripts' / 'gen_requirements_lock.py')


@contextlib.contextmanager
def fake_platform(windows: bool = False, macos: bool = False, linux: bool = False):
    """把 core.platform_compat 的平台常量切到指定平台（与 test_build_ui 同款）。"""
    with patch.object(pc, 'IS_WINDOWS', windows), \
            patch.object(pc, 'IS_MACOS', macos), \
            patch.object(pc, 'IS_LINUX', linux), \
            patch.object(pc, 'EXE_SUFFIX', '.exe' if windows else ''), \
            patch.object(pc, 'path_sep', return_value=';' if windows else ':'):
        yield


def _read(path: Path) -> str:
    return path.read_text(encoding='utf-8')


def _requirement_pins(*paths: Path) -> dict:
    """解析 requirements 文件里的直接 ``name==version`` pin（忽略注释与选项行）。"""
    pins = {}
    for path in paths:
        for raw in _read(path).splitlines():
            line = raw.split('#', 1)[0].strip()
            if not line or line.startswith('-') or '==' not in line:
                continue
            name, version = line.split('==', 1)
            pins[name.strip()] = version.strip().split(';', 1)[0].strip()
    return pins


def _bumped_version(version: str) -> str:
    """构造与当前 pin 不同且仍是合法版本串的值（避免测试写死版本号）。"""
    parts = version.split('.')
    if parts[-1].isdigit():
        parts[-1] = str(int(parts[-1]) + 1)
        return '.'.join(parts)
    return version + '.999'


def _snapshot_tree(root: Path):
    """记录目录树内每个条目的类型 / mtime / 大小 / 哈希（自检无副作用断言用）。"""
    entries = []
    for path in sorted(root.rglob('*')):
        rel = path.relative_to(root).as_posix()
        info = path.stat()
        if path.is_dir():
            entries.append((rel, 'dir', info.st_mtime_ns))
        else:
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            entries.append((rel, 'file', info.st_mtime_ns, info.st_size, digest))
    return entries


def _usage_block(text: str) -> str:
    """提取 shell 脚本 usage heredoc 内容（``cat <<'EOF' ... EOF``）。"""
    start = text.index("cat <<'EOF'")
    rest = text[start:]
    end = rest.index('\nEOF')
    return rest[:end]


def _workflow_run_scripts(text: str):
    """逐块提取 workflow 的 ``run:`` 脚本内容（含多行块）。"""
    lines = text.splitlines()
    index = 0
    while index < len(lines):
        line = lines[index]
        match = re.match(r'^(\s+)(?:-\s+)?run:\s*(.*)$', line)
        if not match:
            index += 1
            continue
        indent = len(match.group(1))
        rest = match.group(2).strip()
        if rest in ('|', '|-', '>', '>-'):
            block = []
            index += 1
            while index < len(lines):
                nxt = lines[index]
                if not nxt.strip():
                    block.append('')
                    index += 1
                    continue
                nxt_indent = len(nxt) - len(nxt.lstrip())
                if nxt_indent <= indent:
                    break
                block.append(nxt)
                index += 1
            yield '\n'.join(block)
            continue
        yield rest
        index += 1


class _FakeResponse:
    """urllib.request.urlopen 的替身：按块吐出内存字节。"""

    def __init__(self, payload: bytes, chunk_size: int = 4096):
        self._chunks = [payload[i:i + chunk_size]
                        for i in range(0, len(payload), chunk_size)] or [b'']
        self.headers = {'Content-Length': str(len(payload))}
        self._index = 0
        self.read_calls = 0

    def read(self, _size: int = -1) -> bytes:
        self.read_calls += 1
        if self._index >= len(self._chunks):
            return b''
        chunk = self._chunks[self._index]
        self._index += 1
        return chunk

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False


def _zip_bytes(members: dict) -> bytes:
    """构造内存 zip（members: {路径: bytes/str}）。"""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w') as archive:
        for name, content in members.items():
            archive.writestr(name, content)
    return buffer.getvalue()


def _sha256_hex(payload: bytes) -> str:
    import hashlib

    return hashlib.sha256(payload).hexdigest()


# ---------------------------------------------------------------------------
# P1 #1 / #3 / #5 / #7 / #12、P2 #1 / #12：CI 与 release workflow 契约
# ---------------------------------------------------------------------------


class TestWorkflowHardening(unittest.TestCase):
    """ci.yml / release.yml：权限、SHA 钉版本、工具版本、依赖哈希、日志隐私。"""

    def setUp(self):
        self.ci = _read(CI_YML)
        self.release = _read(RELEASE_YML)

    def test_ci_has_minimal_permissions(self):
        self.assertIn('permissions:\n  contents: read', self.ci)
        self.assertNotIn('contents: write', self.ci,
                         'CI 不应申请写权限（fork PR 只读）')

    def test_release_has_minimal_top_level_permissions(self):
        self.assertIn('permissions:\n  contents: read', self.release)
        # 只有 release-assets job 需要写权限创建 Release
        self.assertIn('permissions:\n      contents: write', self.release)

    def test_actions_are_pinned_to_40_char_sha(self):
        pattern = re.compile(r'^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+@[0-9a-f]{40}$')
        for name, text in (('ci.yml', self.ci), ('release.yml', self.release)):
            uses = [line.strip() for line in text.splitlines()
                    if re.match(r'^\s*-?\s*uses:', line)]
            self.assertTrue(uses, f'{name} 没有 uses 行')
            for line in uses:
                token = line.split('uses:', 1)[1].strip().split()[0]
                with self.subTest(workflow=name, use=token):
                    self.assertRegex(token, pattern,
                                     'Actions 必须 pin 到 40 位 commit SHA（不要用 @vN）')

    def test_no_expression_interpolation_in_run_blocks(self):
        """不可信插值不得进入 run:（secrets / inputs / github 上下文只在 env 里用）。"""
        for name, text in (('ci.yml', self.ci), ('release.yml', self.release)):
            scripts = list(_workflow_run_scripts(text))
            self.assertTrue(scripts, f'{name} 没解析到 run 脚本')
            for script in scripts:
                with self.subTest(workflow=name, script=script.splitlines()[0] if script else ''):
                    self.assertNotIn('${{', script,
                                     'run 脚本里不应直接插值表达式；请走 env:')

    def test_ci_no_longer_uploads_history_artifacts(self):
        self.assertNotIn('history/*.json', self.ci)
        self.assertNotIn('history/*.log', self.ci)
        self.assertNotIn('ci-logs-', self.ci)
        self.assertNotIn('上传失败时的运行日志', self.ci)

    def test_ci_installs_from_hash_lock_without_pip_upgrade(self):
        self.assertNotIn('--upgrade pip', self.ci)
        self.assertNotIn('--upgrade pip', self.release)
        self.assertNotIn('pip install -r requirements-dev.txt', self.ci)
        self.assertNotIn('pip install -r requirements-dev.txt', self.release)
        self.assertGreaterEqual(self.ci.count('--require-hashes -r requirements.lock'), 3)
        self.assertGreaterEqual(self.release.count('--require-hashes -r requirements.lock'), 2)
        # 锁文件必须进入 setup-python 的缓存键，否则缓存与锁文件不同步
        self.assertGreaterEqual(self.ci.count('requirements.lock'), 6)
        self.assertGreaterEqual(self.release.count('requirements.lock'), 4)

    def test_ci_checks_lock_pins_offline_before_install(self):
        """F-006：CI 在安装依赖前离线校验 requirements 直接 pin 与 lock 一致。"""
        marker = 'python scripts/gen_requirements_lock.py --check-direct'
        self.assertIn(marker, self.ci)
        install = self.ci.index(
            'python -m pip install --require-hashes -r requirements.lock')
        self.assertLess(self.ci.index(marker), install,
                        '离线一致性检查必须在安装锁文件依赖之前运行')
        # 检查步骤不能联网调 --check / --verify
        self.assertNotIn('gen_requirements_lock.py --check\n', self.ci)
        self.assertNotIn('gen_requirements_lock.py --verify', self.ci)

    def test_lint_gate_covers_unused_imports_and_vars_repo_wide(self):
        """F-007 / 批次 4：F401/F841 纳入全仓 ruff 规则集，CI 直接跑 `ruff check .`。"""
        ruff_text = _read(ROOT / 'ruff.toml')
        select_match = re.search(
            r'^\[lint\]\s*\n(?:.*\n)*?select\s*=\s*\[([^\]]*)\]', ruff_text, re.M)
        self.assertIsNotNone(select_match, 'ruff.toml 缺少 [lint] select')
        selected = re.findall(r'"([^"]+)"', select_match.group(1))
        for rule in ('E9', 'F63', 'F7', 'F82', 'F401', 'F841'):
            with self.subTest(rule=rule):
                self.assertIn(rule, selected)
        lint_job = self.ci.split('\n  test:\n', 1)[0]
        self.assertIn('ruff check .', lint_job, 'CI lint job 必须执行全仓 ruff check .')
        self.assertNotIn('--select F401,F841', self.ci,
                         '不应保留只查生产路径的旧专项命令')

    def test_ci_lint_runs_mypy_after_install(self):
        lint_job = self.ci.split('\n  test:\n', 1)[0]
        install = lint_job.index(
            'python -m pip install --require-hashes -r requirements.lock')
        self.assertIn('python -m mypy', lint_job)
        self.assertGreater(lint_job.index('python -m mypy'), install,
                           'mypy 必须在锁文件依赖安装之后运行')

    def test_release_test_job_runs_mypy_after_install(self):
        release_test = self.release.split('\n  build:\n', 1)[0]
        install = release_test.index(
            'python -m pip install --require-hashes -r requirements.lock')
        self.assertIn('python -m mypy', release_test)
        self.assertGreater(release_test.index('python -m mypy'), install,
                           '发版测试闸门的 mypy 必须在依赖安装之后运行')

    def test_mypy_scope_includes_core_and_scripts_but_not_gui_tui(self):
        pyproject = _read(ROOT / 'pyproject.toml')
        files_match = re.search(r'^files\s*=\s*\[(.*?)\]', pyproject, re.M | re.S)
        self.assertIsNotNone(files_match, 'pyproject.toml 缺少 mypy files 配置')
        files = re.findall(r'"([^"]+)"', files_match.group(1))
        self.assertIn('core', files)
        for script in (
            'scripts/gen_requirements_lock.py',
            'scripts/release_notes.py',
            'scripts/fetch_libmpv.py',
            'scripts/mpv_smoke.py',
            'scripts/verify_release.py',
            'scripts/e2e_smoke.py',
        ):
            with self.subTest(script=script):
                self.assertIn(script, files)
        for excluded in ('gui', 'tui', 'main.py', 'tui.py', 'build.py'):
            with self.subTest(excluded=excluded):
                self.assertNotIn(excluded, files)
        self.assertIn('mypy==', _read(ROOT / 'requirements-dev.txt'))

    def test_appimagetool_is_pinned_and_verified(self):
        for name, text in (('ci.yml', self.ci), ('release.yml', self.release)):
            with self.subTest(workflow=name):
                self.assertNotIn('releases/download/continuous', text)
                self.assertNotIn('AppImageKit/releases', text)
                self.assertIn('packaging/linux/fetch_appimagetool.py', text)
                self.assertIn('APPIMAGETOOL_RUNTIME', text)
                self.assertIn('${{ github.workspace }}/tmp/appimage-tools/runtime', text)

    def test_release_pins_innosetup_version(self):
        self.assertIn('choco install innosetup --version=6.7.1 --no-progress -y', self.release)
        self.assertNotIn('choco install innosetup --no-progress -y', self.release)

    def test_release_keeps_p0_ffmpeg_pins_and_asset_gates(self):
        self.assertIn('FFMPEG_URL:', self.release)
        self.assertIn('FFMPEG_SHA256:', self.release)
        self.assertIn("FFMPEG_REQUIRE_HASH: 'true'", self.release)
        self.assertIn('builds/packages/ffmpeg-', self.release)
        self.assertNotIn('builds/ffmpeg-release-essentials.zip', self.release)
        # release 闸门 / 资产断言不能因为签名改动被删
        self.assertIn('require_count', self.release)
        self.assertIn('SHA256SUMS.txt', self.release)
        self.assertIn('!= "v${v}"', self.release)

    def test_release_wires_optional_signing_secrets(self):
        for token in (
            'WINDOWS_CERT_PFX_BASE64: ${{ secrets.WINDOWS_CERT_PFX_BASE64 }}',
            'WINDOWS_CERT_PASSWORD: ${{ secrets.WINDOWS_CERT_PASSWORD }}',
            'MACOS_SIGN_IDENTITY: ${{ secrets.MACOS_SIGN_IDENTITY }}',
            'MACOS_CERT_P12_BASE64: ${{ secrets.MACOS_CERT_P12_BASE64 }}',
            'MACOS_CERT_PASSWORD: ${{ secrets.MACOS_CERT_PASSWORD }}',
            'MACOS_NOTARY_APPLE_ID: ${{ secrets.MACOS_NOTARY_APPLE_ID }}',
            'MACOS_NOTARY_PASSWORD: ${{ secrets.MACOS_NOTARY_PASSWORD }}',
            'MACOS_NOTARY_TEAM_ID: ${{ secrets.MACOS_NOTARY_TEAM_ID }}',
        ):
            with self.subTest(token=token):
                self.assertIn(token, self.release)
        # 未配置证书时跳过并记录（不因缺 secrets 失败）
        self.assertIn('未配置 WINDOWS_CERT_PFX_BASE64 secret', self.release)
        self.assertIn('未配置 MACOS_CERT_P12_BASE64 secret', self.release)
        # secrets 只注入到对应步骤（不做 job 级全局 env，避免扩散到无关步骤）
        self.assertIn(
            '        env:\n          MACOS_SIGN_IDENTITY: ${{ secrets.MACOS_SIGN_IDENTITY }}',
            self.release)
        self.assertNotIn('    env:\n      MACOS_SIGN_IDENTITY', self.release,
                         '签名 secrets 不应做成 job 级 env')

    def test_smoke_switches_documented_and_used(self):
        self.assertIn('MC_GUI_SMOKE', self.ci)
        self.assertIn('MC_TUI_SMOKE', self.ci)
        source = _read(ROOT / 'main.py')
        for token in ('MC_GUI_SMOKE', '--self-test', '退出码', '0'):
            self.assertIn(token, source)


# ---------------------------------------------------------------------------
# P1 #3：appimagetool + runtime 固定版本 / SHA256
# ---------------------------------------------------------------------------


class TestAppImageToolPin(unittest.TestCase):
    """固定 release + SHA256 的工具下载脚本（不联网：只校验常量与本地校验逻辑）。"""

    def test_constants_pin_specific_release(self):
        self.assertEqual(fetch_appimagetool.APPIMAGETOOL_VERSION, '1.9.1')
        self.assertEqual(fetch_appimagetool.RUNTIME_VERSION, '20251108')
        for arch in ('x86_64', 'aarch64'):
            tool_url = fetch_appimagetool.APPIMAGETOOL_URLS[arch]
            runtime_url = fetch_appimagetool.RUNTIME_URLS[arch]
            self.assertTrue(tool_url.startswith('https://'))
            self.assertTrue(runtime_url.startswith('https://'))
            self.assertNotIn('continuous', tool_url)
            self.assertNotIn('latest', tool_url)
            self.assertNotIn('continuous', runtime_url)
            self.assertNotIn('latest', runtime_url)
            self.assertIn('/releases/download/1.9.1/', tool_url)
            self.assertIn('/releases/download/20251108/', runtime_url)
            for digest in (fetch_appimagetool.APPIMAGETOOL_SHA256[arch],
                           fetch_appimagetool.RUNTIME_SHA256[arch]):
                self.assertRegex(digest, r'^[0-9a-f]{64}$')

    def test_locked_digests_match_verified_upstream(self):
        """锁定经 GitHub Release API 核对过的 SHA256 / 大小（升级时需同步更新）。"""
        self.assertEqual(
            fetch_appimagetool.APPIMAGETOOL_SHA256['x86_64'],
            'ed4ce84f0d9caff66f50bcca6ff6f35aae54ce8135408b3fa33abfc3cb384eb0')
        self.assertEqual(fetch_appimagetool.APPIMAGETOOL_SIZE['x86_64'], 15_092_216)
        self.assertEqual(
            fetch_appimagetool.RUNTIME_SHA256['x86_64'],
            '2fca8b443c92510f1483a883f60061ad09b46b978b2631c807cd873a47ec260d')
        self.assertEqual(fetch_appimagetool.RUNTIME_SIZE['x86_64'], 944_632)

    def test_normalize_arch(self):
        self.assertEqual(fetch_appimagetool.normalize_arch('x86_64'), 'x86_64')
        self.assertEqual(fetch_appimagetool.normalize_arch('AMD64'), 'x86_64')
        self.assertEqual(fetch_appimagetool.normalize_arch('aarch64'), 'aarch64')
        self.assertEqual(fetch_appimagetool.normalize_arch('arm64'), 'aarch64')
        with self.assertRaises(fetch_appimagetool.FetchError):
            fetch_appimagetool.normalize_arch('riscv64')

    def test_download_verified_accepts_matching_file(self):
        payload = b'fake-appimage-tool'
        url = 'https://example.invalid/tool.AppImage'
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / 'tool.AppImage'
            with patch.object(fetch_appimagetool.urllib.request, 'urlopen',
                              return_value=_FakeResponse(payload)):
                result = fetch_appimagetool.download_verified(
                    url, target,
                    expected_sha256=_sha256_hex(payload),
                    expected_size=len(payload),
                    label='appimagetool')
            self.assertEqual(result, target)
            self.assertEqual(target.read_bytes(), payload)

    def test_download_verified_rejects_hash_mismatch_and_removes_file(self):
        payload = b'evil-tool'
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / 'tool.AppImage'
            with patch.object(fetch_appimagetool.urllib.request, 'urlopen',
                              return_value=_FakeResponse(payload)):
                with self.assertRaises(fetch_appimagetool.FetchError) as ctx:
                    fetch_appimagetool.download_verified(
                        'https://example.invalid/tool', target,
                        expected_sha256='0' * 64, expected_size=len(payload),
                        label='appimagetool')
            self.assertIn('SHA256', str(ctx.exception))
            self.assertFalse(target.exists(), '校验失败必须删除已写入的文件')

    def test_download_verified_rejects_size_mismatch(self):
        payload = b'short'
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / 'runtime'
            with patch.object(fetch_appimagetool.urllib.request, 'urlopen',
                              return_value=_FakeResponse(payload)):
                with self.assertRaises(fetch_appimagetool.FetchError) as ctx:
                    fetch_appimagetool.download_verified(
                        'https://example.invalid/runtime', target,
                        expected_sha256=_sha256_hex(payload),
                        expected_size=len(payload) + 10, label='runtime')
            self.assertIn('大小不符', str(ctx.exception))
            self.assertFalse(target.exists())

    def test_download_verified_rejects_non_https_before_network(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(fetch_appimagetool.urllib.request, 'urlopen',
                              side_effect=AssertionError('不应发起网络请求')):
                with self.assertRaises(fetch_appimagetool.FetchError):
                    fetch_appimagetool.download_verified(
                        'http://example.invalid/tool', Path(tmp) / 'x',
                        expected_sha256='a' * 64, expected_size=1)

    def test_fetch_tools_downloads_both_with_pinned_constants(self):
        calls = []

        def fake_download(url, target, **kwargs):
            calls.append((url, Path(target).name, kwargs['expected_sha256']))
            Path(target).parent.mkdir(parents=True, exist_ok=True)
            Path(target).write_bytes(b'x')
            return Path(target)

        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(fetch_appimagetool, 'download_verified', side_effect=fake_download):
                paths = fetch_appimagetool.fetch_tools(Path(tmp), 'x86_64')
            self.assertTrue(paths['appimagetool'].exists())
            self.assertTrue(paths['runtime'].exists())
        self.assertEqual([c[1] for c in calls], ['appimagetool.AppImage', 'runtime'])
        self.assertEqual(calls[0][0], fetch_appimagetool.APPIMAGETOOL_URLS['x86_64'])
        self.assertEqual(calls[1][0], fetch_appimagetool.RUNTIME_URLS['x86_64'])
        self.assertEqual(calls[0][2], fetch_appimagetool.APPIMAGETOOL_SHA256['x86_64'])
        self.assertEqual(calls[1][2], fetch_appimagetool.RUNTIME_SHA256['x86_64'])


# ---------------------------------------------------------------------------
# P1 #2 / P2 #13：zip-slip 与打包白名单
# ---------------------------------------------------------------------------


class TestZipSlip(unittest.TestCase):
    """download_ffmpeg 的 zip 解压必须拒绝越界成员（旧 str.startswith 可被绕过）。"""

    def _run_download(self, payload: bytes, target_dir: Path, out: io.StringIO):
        with fake_platform(windows=True), \
                patch.object(build, 'FFMPEG_REQUIRE_HASH', True), \
                patch.object(build, 'FFMPEG_SHA256', _sha256_hex(payload)), \
                patch.object(build.urllib.request, 'urlopen',
                             return_value=_FakeResponse(payload)), \
                contextlib.redirect_stdout(out):
            return build.download_ffmpeg(target_dir)

    def test_safe_extract_rejects_parent_traversal(self):
        payload = _zip_bytes({'../temp-evil/x.exe': b'evil'})
        with tempfile.TemporaryDirectory() as tmp:
            zip_path = Path(tmp) / 'evil.zip'
            zip_path.write_bytes(payload)
            extract_dir = Path(tmp) / 'ffmpeg' / 'temp'
            with self.assertRaises(ValueError) as ctx:
                build.safe_extract_zip(zip_path, extract_dir)
            self.assertIn('非法压缩包路径', str(ctx.exception))
            self.assertFalse((Path(tmp) / 'ffmpeg' / 'temp-evil').exists())

    def test_safe_extract_rejects_backslash_and_absolute(self):
        for member in ('..\\temp-evil\\x.exe', '/tmp/evil.exe', 'a/../../evil.txt'):
            with self.subTest(member=member):
                payload = _zip_bytes({member: b'evil'})
                with tempfile.TemporaryDirectory() as tmp:
                    zip_path = Path(tmp) / 'evil.zip'
                    zip_path.write_bytes(payload)
                    with self.assertRaises(ValueError):
                        build.safe_extract_zip(zip_path, Path(tmp) / 'out')

    def test_safe_extract_accepts_nested_members(self):
        payload = _zip_bytes({'ffmpeg-9.1/bin/ffmpeg.exe': b'ff', 'readme.txt': b'doc'})
        with tempfile.TemporaryDirectory() as tmp:
            zip_path = Path(tmp) / 'ok.zip'
            zip_path.write_bytes(payload)
            extract_dir = Path(tmp) / 'out'
            build.safe_extract_zip(zip_path, extract_dir)
            self.assertEqual((extract_dir / 'ffmpeg-9.1' / 'bin' / 'ffmpeg.exe').read_bytes(), b'ff')
            self.assertEqual((extract_dir / 'readme.txt').read_bytes(), b'doc')

    def test_download_ffmpeg_rejects_traversal_zip(self):
        payload = _zip_bytes({
            '../temp-evil/x.exe': b'evil',
            'ffmpeg-9.1/bin/ffmpeg.exe': b'ff',
        })
        out = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp:
            target_dir = Path(tmp) / 'ffmpeg'
            target_dir.mkdir()
            ok = self._run_download(payload, target_dir, out)
            self.assertFalse(ok)
            self.assertIn('非法压缩包路径', out.getvalue())
            # 旧实现会把 x.exe 写进 ffmpeg/temp-evil/（extract_dir 之外）
            self.assertFalse((target_dir / 'temp-evil').exists())
            self.assertFalse((Path(tmp) / 'temp-evil').exists())
            self.assertFalse((target_dir / 'ffmpeg.exe').exists())
            # 失败后清理半成品 zip / 临时目录
            self.assertFalse((target_dir / 'ffmpeg.zip').exists())
            self.assertFalse((target_dir / 'temp').exists())

    def test_download_ffmpeg_copies_only_whitelisted_files(self):
        payload = _zip_bytes({
            'ffmpeg-9.1/bin/ffmpeg.exe': b'ff',
            'ffmpeg-9.1/bin/ffprobe.exe': b'fp',
            'ffmpeg-9.1/bin/avcodec-62.dll': b'av',
            'ffmpeg-9.1/bin/swresample-6.dll': b'sw',
            'ffmpeg-9.1/bin/evil.dll': b'bad',
            'ffmpeg-9.1/bin/ffplay.exe': b'play',
        })
        out = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp:
            target_dir = Path(tmp) / 'ffmpeg'
            target_dir.mkdir()
            ok = self._run_download(payload, target_dir, out)
            self.assertTrue(ok)
            names = {p.name for p in target_dir.iterdir()}
            self.assertEqual(names, {'ffmpeg.exe', 'ffprobe.exe',
                                     'avcodec-62.dll', 'swresample-6.dll'})
            self.assertIn('未在打包白名单，已忽略: evil.dll', out.getvalue())
            self.assertIn('未在打包白名单，已忽略: ffplay.exe', out.getvalue())


class TestBundlingWhitelist(unittest.TestCase):
    """P2 #13：ffmpeg/ 与 libmpv/ 只收显式白名单，白名单外文件只告警不打包。"""

    def test_is_bundled_binary_windows_whitelist(self):
        with fake_platform(windows=True):
            for name in ('ffmpeg.exe', 'ffprobe.exe', 'avcodec-62.dll',
                         'avutil-60.dll', 'avformat-62.dll', 'avfilter-11.dll',
                         'avdevice-62.dll', 'swresample-6.dll', 'swscale-9.dll'):
                with self.subTest(name=name):
                    self.assertTrue(build.is_bundled_binary(Path(name)))
            for name in ('ffplay.exe', 'foo.dll', 'libmpvX.dll', 'evil.exe',
                         'readme.txt', 'ffmpeg', 'libavcodec.so.60'):
                with self.subTest(name=name):
                    self.assertFalse(build.is_bundled_binary(Path(name)))

    def test_is_bundled_binary_posix_whitelist(self):
        with fake_platform(linux=True):
            for name in ('ffmpeg', 'ffprobe', 'libavcodec.so.60', 'libavutil.dylib',
                         'libswscale.so.8', 'libavformat.62.dylib'):
                with self.subTest(name=name):
                    self.assertTrue(build.is_bundled_binary(Path(name)))
            for name in ('ffplay', 'evil.so', 'libmpv.so.2', 'foo.dylib',
                         'readme.txt', 'ffmpeg.exe'):
                with self.subTest(name=name):
                    self.assertFalse(build.is_bundled_binary(Path(name)))

    def test_is_libmpv_binary_whitelist(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in ('libmpv-2.dll', 'libmpv.dll', 'opengl32sw.dll',
                         'libmpv.so', 'libmpv.so.2', 'libmpv.dylib', 'libmpv.2.dylib'):
                path = root / name
                path.write_bytes(b'x')
                with self.subTest(name=name):
                    self.assertTrue(build.is_libmpv_binary(path))
            for name in ('libmpvX.dll', 'libmpv_extra.dll', 'foo.dll',
                         'opengl32sw_evil.dll', 'LICENSE.GPL', 'readme.txt'):
                path = root / name
                path.write_bytes(b'x')
                with self.subTest(name=name):
                    self.assertFalse(build.is_libmpv_binary(path))

    def test_collect_binaries_warns_and_ignores_unlisted(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ffmpeg_dir = root / 'ffmpeg'
            ffmpeg_dir.mkdir()
            for name in ('ffmpeg.exe', 'ffprobe.exe', 'avcodec-62.dll',
                         'evil.dll', 'libmpvX.dll', 'ffplay.exe', 'readme.txt'):
                (ffmpeg_dir / name).write_text('x', encoding='utf-8')
            out = io.StringIO()
            with fake_platform(windows=True), patch.object(build, 'ROOT', root), \
                    contextlib.redirect_stdout(out):
                names = {Path(src).name
                         for src, _dst in build.collect_binaries(verbose=True)}
        self.assertEqual(names, {'ffmpeg.exe', 'ffprobe.exe', 'avcodec-62.dll'})
        text = out.getvalue()
        for ignored in ('evil.dll', 'libmpvX.dll', 'ffplay.exe'):
            self.assertIn(f'未在打包白名单，已忽略: {ignored}', text)
        self.assertNotIn('readme.txt', text, '文档类文件不应被当作二进制告警')

    def test_collect_libmpv_warns_and_ignores_unlisted(self):
        with tempfile.TemporaryDirectory() as tmp:
            libmpv = Path(tmp) / 'libmpv'
            libmpv.mkdir()
            for name in ('libmpv-2.dll', 'libmpvX.dll', 'evil.dll',
                         'LICENSE.GPL', 'README.md'):
                (libmpv / name).write_text('x', encoding='utf-8')
            out = io.StringIO()
            with patch.object(build, 'LIBMPV_DIR', libmpv), \
                    contextlib.redirect_stdout(out):
                names = {Path(src).name
                         for src, _dst in build.collect_libmpv_binaries(verbose=True)}
        self.assertEqual(names, {'libmpv-2.dll'})
        text = out.getvalue()
        self.assertIn('libmpv/ 中未在白名单的运行库，已忽略: libmpvX.dll', text)
        self.assertIn('libmpv/ 中未在白名单的运行库，已忽略: evil.dll', text)
        self.assertNotIn('LICENSE.GPL', text)
        self.assertNotIn('README.md', text)

    def test_no_rglob_dll_dump_or_string_prefix_check(self):
        source = _read(ROOT / 'build.py')
        self.assertNotIn('rglob("*.dll")', source)
        self.assertNotIn('if not str(target).startswith(str(base))', source)
        self.assertIn('is_relative_to', source)


# ---------------------------------------------------------------------------
# P2 #3：build.py 交互确认 EOFError
# ---------------------------------------------------------------------------


class TestBuildInteractiveEOF(unittest.TestCase):
    def test_eof_is_treated_as_no(self):
        out = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp:
            with fake_platform(windows=True), \
                    patch.object(build, 'ROOT', Path(tmp)), \
                    patch.object(build, 'AUTO_DOWNLOAD', False), \
                    patch.object(build, 'FFMPEG_SOURCE', ''), \
                    patch.object(build, 'SKIP_CONFIRM', False), \
                    patch('builtins.input', side_effect=EOFError), \
                    contextlib.redirect_stdout(out):
                code = build.main(['--ui', 'gui', '--variant', 'full'])
        text = out.getvalue()
        self.assertEqual(code, 1)
        self.assertIn('EOF', text)
        self.assertIn('已取消', text)


# ---------------------------------------------------------------------------
# P2 #4：pack_release 输出目录约束 / 原子覆盖 / 异常处理
# ---------------------------------------------------------------------------


class TestPackReleaseHardening(unittest.TestCase):
    def _make_product(self, root: Path, folder: str = 'MediaConverter-slim') -> Path:
        product = root / folder
        product.mkdir(parents=True, exist_ok=True)
        (product / 'bin').write_text('bin', encoding='utf-8')
        return product

    def test_pack_rejects_dist_outside_project(self):
        with tempfile.TemporaryDirectory() as tmp, \
                tempfile.TemporaryDirectory() as outside:
            root = Path(tmp)
            self._make_product(root)
            with self.assertRaises(ValueError) as ctx:
                pack_release.pack(root, Path(outside) / 'dist-release', 'v9.9.9')
            self.assertIn('项目目录内', str(ctx.exception))
            self.assertFalse((Path(outside) / 'dist-release').exists())

    def test_pack_rejects_project_root_as_dist(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._make_product(root)
            with self.assertRaises(ValueError):
                pack_release.pack(root, root, 'v9.9.9')

    def test_main_reports_outside_dist_without_traceback(self):
        out = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp, \
                tempfile.TemporaryDirectory() as outside:
            root = Path(tmp)
            self._make_product(root)
            with patch.object(pack_release, 'ROOT', root), \
                    contextlib.redirect_stdout(out):
                code = pack_release.main(['--dist', str(Path(outside) / 'dist-release')])
        self.assertEqual(code, 1)
        text = out.getvalue()
        self.assertIn('项目目录内', text)
        self.assertIn('--dist', text)
        self.assertNotIn('Traceback', text)

    def test_main_catches_oserror(self):
        out = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(pack_release, 'ROOT', Path(tmp)), \
                    patch.object(pack_release, 'pack', side_effect=OSError('disk full')), \
                    contextlib.redirect_stdout(out):
                code = pack_release.main(['--dist', str(Path(tmp) / 'dist-release')])
        self.assertEqual(code, 1)
        self.assertIn('写入发布包失败', out.getvalue())
        self.assertIn('disk full', out.getvalue())

    def test_failed_archive_write_keeps_existing_output_and_cleans_partial(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            product = self._make_product(root)
            out_dir = root / 'dist-release'
            out_dir.mkdir()
            dst = out_dir / 'MediaConverter-v9.9.9-slim.zip'
            dst.write_bytes(b'OLD-ARCHIVE')

            with patch.object(pack_release, 'iter_product_files',
                              side_effect=OSError('cannot list')):
                with self.assertRaises(OSError):
                    pack_release.make_zip(product, dst)
            self.assertEqual(dst.read_bytes(), b'OLD-ARCHIVE')
            self.assertEqual(list(out_dir.glob('*.partial')), [])

            with patch.object(pack_release.os, 'replace',
                              side_effect=OSError('target locked')):
                with self.assertRaises(OSError):
                    pack_release.make_zip(product, dst)
            self.assertEqual(dst.read_bytes(), b'OLD-ARCHIVE')
            self.assertEqual(list(out_dir.glob('*.partial')), [])

            # 正常路径：原子替换旧归档
            pack_release.make_zip(product, dst)
            self.assertTrue(zipfile.is_zipfile(dst))
            self.assertEqual(list(out_dir.glob('*.partial')), [])

    def test_failed_tar_gz_write_keeps_existing_output_and_cleans_partial(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            product = self._make_product(root)
            out_dir = root / 'dist-release'
            out_dir.mkdir()
            dst = out_dir / 'MediaConverter-v9.9.9-slim.tar.gz'
            dst.write_bytes(b'OLD-TAR')

            with patch.object(pack_release.os, 'replace',
                              side_effect=OSError('target locked')):
                with self.assertRaises(OSError):
                    pack_release.make_tar_gz(product, dst)
            self.assertEqual(dst.read_bytes(), b'OLD-TAR')
            self.assertEqual(list(out_dir.glob('*.partial')), [])


# ---------------------------------------------------------------------------
# P2 #5 / #6 + P1 #4：build_installer 超时 / 异常 / 条件签名 / Inno 卸载清理
# ---------------------------------------------------------------------------


class _Result:
    def __init__(self, returncode: int = 0, stdout: str = '', stderr: str = ''):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


class TestInstallerHardening(unittest.TestCase):
    def _clean_sign_env(self):
        env = {key: '' for key in (
            build_installer.SIGN_PFX_ENV, build_installer.SIGN_PASSWORD_ENV,
            build_installer.SIGNTOOL_ENV, build_installer.TIMESTAMP_URL_ENV)}
        return patch.dict(os.environ, env, clear=False)

    def test_compile_variant_passes_timeout(self):
        recorded = {}

        def fake_run(cmd, **kwargs):
            recorded['kwargs'] = kwargs
            return _Result(0)

        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp)
            (out_dir / build_installer.output_name('gui-full')).write_text('x', encoding='utf-8')
            with patch.object(build_installer, 'OUTPUT_DIR', out_dir), \
                    patch.object(build_installer.subprocess, 'run', side_effect=fake_run), \
                    contextlib.redirect_stdout(io.StringIO()):
                ok = build_installer.compile_variant('ISCC.exe', 'gui-full')
        self.assertTrue(ok)
        self.assertEqual(recorded['kwargs']['timeout'], build_installer.ISCC_TIMEOUT_SECONDS)
        self.assertEqual(build_installer.ISCC_TIMEOUT_SECONDS, 1800)

    def test_compile_variant_handles_oserror(self):
        out = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(build_installer, 'OUTPUT_DIR', Path(tmp)), \
                    patch.object(build_installer.subprocess, 'run',
                                 side_effect=OSError('access denied')), \
                    contextlib.redirect_stdout(out):
                ok = build_installer.compile_variant('ISCC.exe', 'gui-slim')
        self.assertFalse(ok)
        self.assertIn('无法执行 ISCC', out.getvalue())
        self.assertIn('access denied', out.getvalue())

    def test_compile_variant_handles_timeout(self):
        out = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(build_installer, 'OUTPUT_DIR', Path(tmp)), \
                    patch.object(build_installer.subprocess, 'run',
                                 side_effect=subprocess.TimeoutExpired('ISCC.exe', 1800)), \
                    contextlib.redirect_stdout(out):
                ok = build_installer.compile_variant('ISCC.exe', 'gui-slim')
        self.assertFalse(ok)
        self.assertIn('超时', out.getvalue())

    def test_signing_disabled_without_cert(self):
        with self._clean_sign_env():
            self.assertIsNone(build_installer.signing_iscc_args())

    def test_signing_args_built_from_env(self):
        with tempfile.TemporaryDirectory() as tmp:
            pfx = Path(tmp) / 'my cert.pfx'
            pfx.write_bytes(b'pfx')
            env = {
                build_installer.SIGN_PFX_ENV: str(pfx),
                build_installer.SIGN_PASSWORD_ENV: 'p@ss$word',
                build_installer.SIGNTOOL_ENV: r'C:\SDK\signtool.exe',
                build_installer.TIMESTAMP_URL_ENV: 'http://timestamp.example',
            }
            with self._clean_sign_env(), patch.dict(os.environ, env, clear=False):
                args = build_installer.signing_iscc_args()
        self.assertIsNotNone(args)
        self.assertEqual(len(args), 2)
        self.assertTrue(args[0].startswith('/Smediaconverter='))
        command = args[0].split('=', 1)[1]
        self.assertIn(r'$qC:\SDK\signtool.exe$q sign /fd sha256', command)
        self.assertIn(f'/f $q{pfx}$q', command)
        self.assertIn('/p $qp@ss$$word$q', command, '密码里的 $ 必须按 Inno 规则转义成 $$')
        self.assertIn('/tr $qhttp://timestamp.example$q', command)
        self.assertIn('/td sha256 $f', command)
        self.assertEqual(args[1], '/DSIGNTOOL_NAME=mediaconverter')

    def test_signing_rejects_partial_or_invalid_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / 'missing.pfx'
            with self._clean_sign_env(), \
                    patch.dict(os.environ, {build_installer.SIGN_PFX_ENV: str(missing)}):
                with self.assertRaises(ValueError) as ctx:
                    build_installer.signing_iscc_args()
                self.assertIn('不存在', str(ctx.exception))
            pfx = Path(tmp) / 'ok.pfx'
            pfx.write_bytes(b'pfx')
            with self._clean_sign_env(), \
                    patch.dict(os.environ, {build_installer.SIGN_PFX_ENV: str(pfx)}):
                with self.assertRaises(ValueError) as ctx:
                    build_installer.signing_iscc_args()
                self.assertIn('WINDOWS_CERT_PASSWORD', str(ctx.exception))
            with self._clean_sign_env(), \
                    patch.dict(os.environ, {
                        build_installer.SIGN_PFX_ENV: str(pfx),
                        build_installer.SIGN_PASSWORD_ENV: 'bad"quote'}):
                with self.assertRaises(ValueError):
                    build_installer.signing_iscc_args()

    def test_compile_variant_redacts_password_in_command_and_tail(self):
        env = {
            build_installer.SIGN_PFX_ENV: 'C:/cert.pfx',
            build_installer.SIGN_PASSWORD_ENV: 'Top$ecret123',
        }
        fake_sign = ['/Smediaconverter=signtool sign /p $qTop$$ecret123$q $f',
                     '/DSIGNTOOL_NAME=mediaconverter']
        out = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp:
            with patch.dict(os.environ, env, clear=False), \
                    patch.object(build_installer, 'OUTPUT_DIR', Path(tmp)), \
                    patch.object(build_installer.subprocess, 'run',
                                 return_value=_Result(
                                     1, stdout='line\npassword Top$ecret123 and Top$$ecret123 leaked')), \
                    contextlib.redirect_stdout(out):
                ok = build_installer.compile_variant('ISCC.exe', 'gui-slim', fake_sign)
        self.assertFalse(ok)
        text = out.getvalue()
        self.assertNotIn('Top$ecret123', text)
        self.assertNotIn('Top$$ecret123', text)
        self.assertIn('已脱敏', text)
        self.assertIn('password *** and *** leaked', text)

    def test_main_reports_bad_signing_config(self):
        out = io.StringIO()
        with self._clean_sign_env(), \
                fake_platform(windows=True), \
                patch.object(build_installer, 'find_iscc', return_value='ISCC.exe'), \
                patch.object(build_installer, 'check_prereqs', return_value=[]), \
                patch.dict(os.environ, {build_installer.SIGN_PFX_ENV: 'Z:/missing.pfx'}), \
                contextlib.redirect_stdout(out):
            code = build_installer.main(['--dry-run', '--variant', 'gui-slim'])
        self.assertEqual(code, 2)
        self.assertIn('代码签名配置错误', out.getvalue())

    def test_main_dry_run_shows_signing_enabled_without_password(self):
        out = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp:
            pfx = Path(tmp) / 'cert.pfx'
            pfx.write_bytes(b'pfx')
            env = {
                build_installer.SIGN_PFX_ENV: str(pfx),
                build_installer.SIGN_PASSWORD_ENV: 'SuperSecret!',
            }
            with self._clean_sign_env(), fake_platform(windows=True), \
                    patch.object(build_installer, 'find_iscc', return_value='ISCC.exe'), \
                    patch.object(build_installer, 'check_prereqs', return_value=[]), \
                    patch.dict(os.environ, env, clear=False), \
                    contextlib.redirect_stdout(out):
                code = build_installer.main(['--dry-run', '--variant', 'gui-slim'])
        text = out.getvalue()
        self.assertEqual(code, 0)
        self.assertIn('/DSIGNTOOL_NAME=mediaconverter', text)
        self.assertIn('已启用', text)
        self.assertNotIn('SuperSecret!', text)

    def test_main_dry_run_reports_unsigned_when_no_cert(self):
        out = io.StringIO()
        with self._clean_sign_env(), fake_platform(windows=True), \
                patch.object(build_installer, 'find_iscc', return_value='ISCC.exe'), \
                patch.object(build_installer, 'check_prereqs', return_value=[]), \
                contextlib.redirect_stdout(out):
            code = build_installer.main(['--dry-run', '--variant', 'gui-slim'])
        text = out.getvalue()
        self.assertEqual(code, 0)
        self.assertIn('未配置代码签名证书', text)
        self.assertNotIn('/DSIGNTOOL_NAME=', text)

    def test_common_iss_has_uninstall_cleanup_and_optional_signtool(self):
        text = (ROOT / 'installer' / 'common.iss').read_text(encoding='utf-8-sig')
        self.assertIn('[UninstallDelete]', text)
        self.assertIn('Type: filesandordirs; Name: "{app}\\tmp"', text)
        self.assertIn('#ifdef SIGNTOOL_NAME', text)
        self.assertIn('SignTool={#SIGNTOOL_NAME}', text)
        # history 有意保留，不能被 UninstallDelete 删掉
        uninstall_section = text.split('[UninstallDelete]', 1)[1].split('[', 1)[0]
        uninstall_effective = '\n'.join(
            line for line in uninstall_section.splitlines()
            if not line.lstrip().startswith(';'))
        self.assertNotIn('history', uninstall_effective)
        # BOM 不得被破坏
        self.assertTrue((ROOT / 'installer' / 'common.iss').read_bytes().startswith(b'\xef\xbb\xbf'))


# ---------------------------------------------------------------------------
# P1 #4 / P2 #14：packaging 脚本（签名 / 公证 / usage）
# ---------------------------------------------------------------------------


class TestPackagingScriptsReview(unittest.TestCase):
    def test_make_dmg_signs_inside_out_without_deep(self):
        text = _read(ROOT / 'packaging' / 'macos' / 'make_dmg.sh')
        code = '\n'.join(line for line in text.splitlines()
                         if not line.lstrip().startswith('#'))
        self.assertNotIn('--deep', code, '不再使用 Apple 不推荐的 codesign --deep 签名')
        self.assertIn('sign_nested_code', text)
        self.assertIn('--options runtime', text)
        self.assertIn('--entitlements', text)
        self.assertIn('--force --sign -', text, '无证书时仍保持 ad-hoc 签名')
        self.assertIn('MACOS_SIGN_IDENTITY', text)
        self.assertIn('codesign --verify --strict', text)
        # 先签嵌套代码，再签 .app 本体
        self.assertLess(text.index('sign_nested_code "$identity"'), text.index('codesign "${bundle_args[@]}"'))

    def test_make_dmg_optional_notarization(self):
        text = _read(ROOT / 'packaging' / 'macos' / 'make_dmg.sh')
        for token in ('notarytool submit', 'stapler staple', 'stapler validate',
                      'MACOS_NOTARY_KEYCHAIN_PROFILE', 'MACOS_NOTARY_APPLE_ID',
                      'MACOS_NOTARY_PASSWORD', 'MACOS_NOTARY_TEAM_ID'):
            with self.subTest(token=token):
                self.assertIn(token, text)
        self.assertIn('跳过公证', text)
        self.assertIn('ad-hoc 签名无法公证', text)

    def test_entitlements_plist(self):
        path = ROOT / 'packaging' / 'macos' / 'entitlements.plist'
        self.assertTrue(path.is_file())
        data = plistlib.loads(path.read_bytes())
        self.assertIs(data.get('com.apple.security.cs.allow-unsigned-executable-memory'), True)
        self.assertIs(data.get('com.apple.security.cs.allow-dyld-environment-variables'), True)
        self.assertIs(data.get('com.apple.security.cs.disable-library-validation'), True)

    def test_build_appimage_passes_pinned_runtime(self):
        text = _read(ROOT / 'packaging' / 'linux' / 'build_appimage.sh')
        self.assertIn('APPIMAGETOOL_RUNTIME', text)
        self.assertIn('--runtime-file', text)
        self.assertIn('--appimage-extract-and-run', text)
        self.assertNotIn('${APPIMAGETOOL_EXTRACT:+', text)

    def test_usage_removes_app_version_env_override(self):
        for relative in ('packaging/linux/build_appimage.sh', 'packaging/macos/make_dmg.sh'):
            with self.subTest(script=relative):
                text = _read(ROOT / relative)
                usage = _usage_block(text)
                self.assertNotIn('APP_VERSION', usage,
                                 'usage 不应再宣传 APP_VERSION 环境变量覆盖')
                self.assertIn('不支持环境变量覆盖', usage)
                self.assertIn('core/constants.py', usage)


# ---------------------------------------------------------------------------
# P1 #6 / #8 + P2 #1 / GUI #13：main.py 日志、异常钩子、自检语义
# ---------------------------------------------------------------------------


class TestMainLogging(unittest.TestCase):
    def setUp(self):
        self.root = logging.getLogger()
        self._saved_handlers = list(self.root.handlers)
        self._saved_level = self.root.level
        self.root.handlers = []

    def tearDown(self):
        self.root.handlers = self._saved_handlers
        self.root.setLevel(self._saved_level)

    def _debug_env(self, value):
        env = dict(os.environ)
        env.pop(app_main.DEBUG_ENV, None)
        if value is not None:
            env[app_main.DEBUG_ENV] = value
        return patch.dict(os.environ, env, clear=True)

    def test_root_level_defaults_to_info(self):
        with self._debug_env(None):
            self.assertEqual(app_main._root_log_level(), logging.INFO)
        with self._debug_env('1'):
            self.assertEqual(app_main._root_log_level(), logging.DEBUG)
        for value in ('0', 'true', 'yes', 'DEBUG'):
            with self._debug_env(value):
                self.assertEqual(app_main._root_log_level(), logging.INFO,
                                 f'只有精确值 1 才启用 DEBUG，收到 {value!r}')

    def test_configure_logging_info_hides_debug(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self._debug_env(None):
                handler = app_main.configure_logging(Path(tmp))
            self.assertIsInstance(handler, logging.handlers.RotatingFileHandler)
            self.assertEqual(self.root.level, logging.INFO)
            logger = logging.getLogger('MediaConverter')
            logger.info('INFO-MARKER')
            logger.debug('DEBUG-MARKER')
            handler.flush()
            log_text = (Path(tmp) / 'converter.log').read_text(encoding='utf-8')
            self.root.removeHandler(handler)
            handler.close()
        self.assertIn('INFO-MARKER', log_text)
        self.assertNotIn('DEBUG-MARKER', log_text)

    def test_configure_logging_debug_env_enables_debug(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self._debug_env('1'):
                handler = app_main.configure_logging(Path(tmp))
            self.assertEqual(self.root.level, logging.DEBUG)
            logger = logging.getLogger('MediaConverter')
            logger.debug('DEBUG-MARKER')
            handler.flush()
            log_text = (Path(tmp) / 'converter.log').read_text(encoding='utf-8')
            self.root.removeHandler(handler)
            handler.close()
        self.assertIn('DEBUG-MARKER', log_text)

    def test_file_handler_failure_falls_back_to_stderr(self):
        stream = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp:
            with self._debug_env(None), \
                    patch.object(app_main, 'RotatingFileHandler',
                                 side_effect=OSError('disk full')), \
                    patch.object(app_main.sys, 'stderr', stream):
                handler = app_main.configure_logging(Path(tmp))
                self.assertIsInstance(handler, logging.StreamHandler)
                logging.getLogger('MediaConverter').warning('FALLBACK-MARKER')
        self.assertIn('FALLBACK-MARKER', stream.getvalue())

    def test_file_handler_failure_without_stderr_uses_null_handler(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self._debug_env(None), \
                    patch.object(app_main, 'RotatingFileHandler',
                                 side_effect=OSError('read-only')), \
                    patch.object(app_main.sys, 'stderr', None):
                handler = app_main.configure_logging(Path(tmp))
                self.assertIsInstance(handler, logging.NullHandler)
                logging.getLogger('MediaConverter').error('SHOULD-NOT-CRASH')
        self.assertIs(self.root.handlers[-1], handler)

    def test_missing_log_dir_falls_back_without_raising(self):
        stream = io.StringIO()
        with self._debug_env(None), patch.object(app_main.sys, 'stderr', stream):
            handler = app_main.configure_logging(None)
        self.assertIsInstance(handler, logging.StreamHandler)
        self.assertIn('日志目录不可用', stream.getvalue())

    def test_hook_installed_before_logging_and_qapplication_in_main(self):
        source = _read(ROOT / 'main.py')
        body = source.split('def main():', 1)[1]
        hooks_at = body.index("install_exception_hooks('MediaConverter')")
        logging_at = body.index('configure_logging(log_dir)')
        app_at = body.index('QApplication(sys.argv)')
        self.assertLess(hooks_at, logging_at, '异常钩子必须先于日志 handler 安装')
        self.assertLess(logging_at, app_at)
        self.assertIn('except OSError', body, 'history_dir() 失败必须兜底')


class TestExceptionHookThrottle(unittest.TestCase):
    """GUI 异常弹窗去重 / 限频（P2 GUI #13），其余只写日志。"""

    def _hook(self, popups, clock):
        return app_main.build_exception_hook(
            'MediaConverter', popup=popups.append, clock=lambda: clock[0])

    def _call(self, hook, exc):
        hook(type(exc), exc, None)

    def test_same_exception_popup_once_per_window(self):
        popups = []
        clock = [100.0]
        hook = self._hook(popups, clock)
        with self.assertLogs('MediaConverter', level='CRITICAL') as logs:
            self._call(hook, ValueError('boom'))
            clock[0] = 110.0
            self._call(hook, ValueError('boom'))
            clock[0] = 159.0
            self._call(hook, ValueError('boom'))
            clock[0] = 161.0
            self._call(hook, ValueError('boom'))
        self.assertEqual(len(popups), 2, '同一异常 60s 内只弹一次，超窗后允许再弹')
        self.assertEqual(len(logs.records), 4, '每次未捕获异常都必须完整写日志')

    def test_different_exceptions_are_rate_limited(self):
        popups = []
        clock = [100.0]
        hook = self._hook(popups, clock)
        with self.assertLogs('MediaConverter', level='CRITICAL'):
            self._call(hook, ValueError('one'))
            clock[0] = 101.0
            self._call(hook, RuntimeError('two'))
            clock[0] = 102.0
            self._call(hook, KeyError('three'))
            clock[0] = 106.0
            self._call(hook, RuntimeError('two'))
        self.assertEqual(popups, ['ValueError: one', 'RuntimeError: two'])

    def test_worker_thread_exception_only_logs(self):
        popups = []
        hook = self._hook(popups, [100.0])
        with self.assertLogs('MediaConverter', level='CRITICAL') as logs:
            thread = threading.Thread(
                target=lambda: hook(ValueError, ValueError('worker boom'), None))
            thread.start()
            thread.join(5)
        self.assertFalse(thread.is_alive())
        self.assertEqual(popups, [], '工作线程异常不能跨线程弹模态框')
        self.assertEqual(len(logs.records), 1)

    def test_keyboard_interrupt_delegates_to_default_hook(self):
        popups = []
        hook = self._hook(popups, [100.0])
        with patch.object(app_main.sys, '__excepthook__') as default_hook:
            hook(KeyboardInterrupt, KeyboardInterrupt(), None)
        default_hook.assert_called_once()
        self.assertEqual(popups, [])

    def test_install_exception_hooks_sets_sys_and_threading_hooks(self):
        sentinel = lambda *args: None  # noqa: E731
        with patch.object(app_main, 'build_exception_hook', return_value=sentinel), \
                patch.object(app_main.sys, 'excepthook', sys.__excepthook__), \
                patch.object(app_main.threading, 'excepthook', threading.__excepthook__):
            app_main.install_exception_hooks('MediaConverter')
            self.assertIs(sys.excepthook, sentinel)
            self.assertIsNot(threading.excepthook, threading.__excepthook__)


class TestGuiSmokeSemantics(unittest.TestCase):
    """P2 #1：自检开关语义 / 退出码 / 不写用户数据。"""

    def test_docstring_documents_switch_semantics(self):
        doc = app_main.__doc__ or ''
        for token in ('MC_GUI_SMOKE=1', '--self-test', '退出码', '0', '1',
                      '不写用户数据', '不是后门'):
            with self.subTest(token=token):
                self.assertIn(token, doc)

    def test_self_test_flag_skips_logging_and_app(self):
        with patch.object(sys, 'argv', ['main.py', '--self-test']), \
                patch.object(app_main, 'gui_smoke_test', return_value=0) as smoke, \
                patch.object(app_main, 'install_exception_hooks',
                             side_effect=AssertionError('自检不应安装异常钩子')), \
                patch.object(app_main, 'configure_logging',
                             side_effect=AssertionError('自检不应写日志')):
            self.assertEqual(app_main.main(), 0)
        smoke.assert_called_once_with()

    def test_smoke_env_only_accepts_exact_one(self):
        with patch.object(sys, 'argv', ['main.py']), \
                patch.dict(os.environ, {app_main.GUI_SMOKE_ENV: '1'}), \
                patch.object(app_main, 'gui_smoke_test', return_value=1) as smoke, \
                patch.object(app_main, 'configure_logging',
                             side_effect=AssertionError('自检不应写日志')):
            self.assertEqual(app_main.main(), 1)
        smoke.assert_called_once_with()

    def test_smoke_env_other_value_does_not_short_circuit(self):
        with patch.object(sys, 'argv', ['main.py']), \
                patch.dict(os.environ, {app_main.GUI_SMOKE_ENV: 'true'}), \
                patch.object(app_main, 'gui_smoke_test',
                             side_effect=AssertionError('只认精确值 1')), \
                patch.object(app_main, 'install_exception_hooks',
                             side_effect=RuntimeError('进入正常启动路径')):
            with self.assertRaises(RuntimeError):
                app_main.main()

    def test_gui_smoke_test_leaves_data_root_untouched(self):
        """F-002：真实自检不创建/修改/删除数据根内的历史、偏好、日志、图标或 tmp 残留。"""
        from PyQt6.QtWidgets import QApplication
        from core import paths as app_paths

        with tempfile.TemporaryDirectory(prefix='mediaconverter-gui-smoke-') as tmp:
            root = Path(tmp)
            history = root / 'history'
            history.mkdir(parents=True)
            (history / '.theme_pref').write_text('{"theme": "dark"}', encoding='utf-8')
            (history / 'converter.log').write_text('existing log\n', encoding='utf-8')
            (history / 'history.json').write_text('{"recent": []}', encoding='utf-8')
            subs = root / 'tmp' / 'subs'
            subs.mkdir(parents=True)
            stale = subs / 'stale.srt'
            stale.write_text('stale', encoding='utf-8')
            old = 1_600_000_000.0
            for target in (stale, subs, root / 'tmp'):
                os.utime(target, (old, old))

            before = _snapshot_tree(root)
            app = QApplication.instance() or QApplication([])
            previous_qss = app.styleSheet()
            try:
                with patch.object(app_paths, 'data_root', lambda: root):
                    self.assertEqual(app_main.gui_smoke_test(), 0)
            finally:
                app.setStyleSheet(previous_qss)

            self.assertEqual(
                _snapshot_tree(root), before,
                'GUI 自检不得新增/修改/删除数据根内任何文件')
            self.assertFalse((history / '.icons').exists())
            self.assertTrue(stale.exists(), '自检不得删除用户 tmp 残留')

    def test_theme_manager_isolated_mode_has_no_disk_side_effects(self):
        """F-002：隔离模式在内存渲染并校验 SVG 图标，不读写偏好/图标缓存。"""
        from PyQt6.QtWidgets import QApplication
        from core import paths as app_paths
        from gui.theme import ThemeManager

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory(prefix='mediaconverter-theme-isolated-') as tmp:
            root = Path(tmp)
            before = _snapshot_tree(root)
            previous_qss = app.styleSheet()
            try:
                with patch.object(app_paths, 'data_root', lambda: root):
                    manager = ThemeManager(app, ROOT, isolated=True)
                    manager.load_theme(manager.current)
                    self.assertTrue(manager.qss_text())
                    self.assertTrue(manager.verify_icons())
                    self.assertIsNone(manager.icon_dir)
            finally:
                app.setStyleSheet(previous_qss)
            self.assertEqual(_snapshot_tree(root), before)


# ---------------------------------------------------------------------------
# P1 #5：requirements.lock 与生成器
# ---------------------------------------------------------------------------


class TestRequirementsLock(unittest.TestCase):
    """锁文件结构 + 生成器纯函数（不联网）。"""

    @classmethod
    def setUpClass(cls):
        cls.lock_text = _read(ROOT / 'requirements.lock')
        cls.req_pins = _requirement_pins(ROOT / 'requirements.txt')
        cls.dev_pins = _requirement_pins(ROOT / 'requirements-dev.txt')
        cls.all_pins = {**cls.req_pins, **cls.dev_pins}
        cls.lock = {}
        cls.hashes = {}
        current = None
        for raw in cls.lock_text.splitlines():
            line = raw.strip()
            if not line or line.startswith('#'):
                continue
            if line.endswith('\\'):
                line = line[:-1].strip()
            if line.startswith('--hash=sha256:'):
                digest = line.split(':', 1)[1]
                cls.hashes[current].append(digest)
                continue
            match = re.match(r'^([A-Za-z0-9_.-]+)==([^\s;]+)(.*)$', line)
            if match:
                current = match.group(1)
                cls.lock[current] = (match.group(2), match.group(3).strip())
                cls.hashes[current] = []

    def test_direct_and_transitive_dependencies_are_pinned(self):
        for name in ('PyQt6', 'textual', 'python-mpv', 'pyinstaller', 'ruff', 'mypy'):
            with self.subTest(direct=name):
                self.assertIn(name, self.all_pins)
        for name, version in self.all_pins.items():
            with self.subTest(name=name):
                self.assertIn(name, self.lock)
                self.assertEqual(self.lock[name][0], version)
        for name in (
            'PyQt6-Qt6', 'rich', 'setuptools', 'pyinstaller-hooks-contrib',
            'platformdirs', 'Pygments',
        ):
            with self.subTest(transitive=name):
                self.assertIn(name, self.lock)
                self.assertRegex(self.lock[name][0], r'^\d+(\.\d+)+')

    def test_every_entry_has_hashes(self):
        self.assertGreaterEqual(len(self.lock), 20)
        for name, (_version, _marker) in self.lock.items():
            with self.subTest(name=name):
                hashes = self.hashes[name]
                self.assertTrue(hashes, f'{name} 缺少 --hash')
                for digest in hashes:
                    self.assertRegex(digest, r'^[0-9a-f]{64}$')
        total = sum(len(v) for v in self.hashes.values())
        self.assertGreater(total, 80, '锁文件应覆盖多平台文件哈希')

    def test_platform_only_dependencies_use_markers(self):
        self.assertIn('sys_platform == "win32"', self.lock['pefile'][1])
        self.assertIn('sys_platform == "win32"', self.lock['pywin32-ctypes'][1])
        self.assertIn('sys_platform == "darwin"', self.lock['macholib'][1])
        # 跨平台通用包不能带 sys_platform 标记，否则会漏装
        for name in ('PyQt6', 'PyQt6-Qt6', 'textual', 'rich', 'pyinstaller', 'ruff', 'mypy'):
            self.assertNotIn('sys_platform', self.lock[name][1])
        # 关键：Win 专属包存在于锁文件里（否则 Windows CI --require-hashes 解析失败）
        self.assertIn('pefile', self.lock)

    def test_dev_requirements_workflow_preserved(self):
        self.assertIn('-r requirements.txt', _read(ROOT / 'requirements-dev.txt'))
        for name in ('PyQt6', 'textual', 'python-mpv'):
            with self.subTest(base=name):
                self.assertIn(name, self.req_pins)
        for name in ('pyinstaller', 'ruff', 'mypy'):
            with self.subTest(dev=name):
                self.assertIn(name, self.dev_pins)
        self.assertTrue((ROOT / 'requirements.lock').is_file())

    def test_generator_parses_requirements_and_markers(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp) / 'base.txt'
            base.write_text(
                f'PyQt6=={self.all_pins["PyQt6"]}\n# comment\n'
                f'textual=={self.all_pins["textual"]}  # inline\n',
                encoding='utf-8')
            dev = Path(tmp) / 'dev.txt'
            dev.write_text(
                f'-r base.txt\npyinstaller=={self.all_pins["pyinstaller"]}\n'
                f'ruff=={self.all_pins["ruff"]}\n',
                encoding='utf-8')
            direct = gen_lock.collect_direct_requirements(dev)
        names = [gen_lock.normalize_name(name) for name, _marker in direct]
        self.assertEqual(names, ['pyqt6', 'textual', 'pyinstaller', 'ruff'])

    def test_direct_manifest_roundtrips_markers(self):
        pins = [
            ('PyQt6', '1.2.3', ''),
            ('demo', '4.5', "sys_platform == 'win32'"),
        ]
        rendered = gen_lock.DIRECT_MANIFEST_PREFIX + gen_lock.format_direct_manifest(pins)
        self.assertEqual(
            gen_lock.parse_direct_manifest(rendered + '\n'),
            [('demo', '4.5', 'sys_platform == "win32"'), ('pyqt6', '1.2.3', '')])

    def test_repo_lock_manifest_matches_direct_pins(self):
        manifest = gen_lock.parse_direct_manifest(self.lock_text)
        self.assertIsNotNone(manifest)
        expected = {
            (gen_lock.normalize_name(name), version, marker)
            for name, version, marker in gen_lock.collect_direct_pin_entries(
                ROOT / 'requirements-dev.txt')
        }
        self.assertEqual(set(manifest), expected)

    def test_generator_marker_inference(self):
        entries = {
            'pyinstaller': {'metadata': {'name': 'pyinstaller', 'requires_dist': [
                'altgraph', "pefile>=2022.5.30; sys_platform == 'win32'",
                "pywin32-ctypes>=0.2.1; sys_platform == 'win32'",
                "macholib>=1.8; sys_platform == 'darwin'",
                "pytest; extra == 'hook-testing'",
            ]}},
            'pefile': {'metadata': {'name': 'pefile', 'requires_dist': []}},
            'pywin32-ctypes': {'metadata': {'name': 'pywin32-ctypes', 'requires_dist': []}},
            'macholib': {'metadata': {'name': 'macholib', 'requires_dist': []}},
            'altgraph': {'metadata': {'name': 'altgraph', 'requires_dist': []}},
        }
        incoming = gen_lock._incoming_markers(entries)
        self.assertEqual(gen_lock._marker_for('pefile', set(), incoming),
                         'sys_platform == "win32"')
        self.assertEqual(gen_lock._marker_for('macholib', set(), incoming),
                         'sys_platform == "darwin"')
        self.assertEqual(gen_lock._marker_for('altgraph', set(), incoming), '')
        self.assertEqual(gen_lock._marker_for('pefile', {'pefile'}, incoming), '',
                         '直接依赖不能加环境标记')

    def test_generator_cli_help(self):
        result = subprocess.run(
            [sys.executable, str(ROOT / 'scripts' / 'gen_requirements_lock.py'), '--help'],
            cwd=str(ROOT), capture_output=True, text=True, encoding='utf-8',
            errors='replace', timeout=60, **pc.no_window_kwargs())
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('--require-hashes', result.stdout)
        self.assertIn('--prefer-installed', result.stdout)
        self.assertIn('--check-direct', result.stdout)

    def test_lock_matches_direct_requirements_offline(self):
        """F-006：仓库当前 requirements*.txt 的直接 pin 与 requirements.lock 完全一致。"""
        gen_lock.check_lock_matches_direct_pins(
            ROOT / 'requirements-dev.txt', ROOT / 'requirements.lock')

    def test_offline_check_rejects_direct_pin_drift(self):
        """F-006：只改 requirements.txt 的 pin 而不更新 lock，离线检查必须失败。"""
        pyqt = self.all_pins['PyQt6']
        bumped = _bumped_version(pyqt)
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            for name in ('requirements.txt', 'requirements-dev.txt', 'requirements.lock'):
                shutil.copyfile(ROOT / name, tmp_dir / name)
            req = tmp_dir / 'requirements.txt'
            req.write_text(
                req.read_text(encoding='utf-8').replace(
                    f'PyQt6=={pyqt}', f'PyQt6=={bumped}'),
                encoding='utf-8')
            with self.assertRaises(gen_lock.LockError) as ctx:
                gen_lock.check_lock_matches_direct_pins(
                    tmp_dir / 'requirements-dev.txt', tmp_dir / 'requirements.lock')
            self.assertIn('PyQt6', str(ctx.exception))
            self.assertIn(bumped, str(ctx.exception))

    def test_offline_check_rejects_dev_pin_drift(self):
        ruff = self.all_pins['ruff']
        bumped = _bumped_version(ruff)
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            for name in ('requirements.txt', 'requirements-dev.txt', 'requirements.lock'):
                shutil.copyfile(ROOT / name, tmp_dir / name)
            dev = tmp_dir / 'requirements-dev.txt'
            dev.write_text(
                dev.read_text(encoding='utf-8').replace(
                    f'ruff=={ruff}', f'ruff=={bumped}'),
                encoding='utf-8')
            with self.assertRaises(gen_lock.LockError) as ctx:
                gen_lock.check_lock_matches_direct_pins(
                    dev, tmp_dir / 'requirements.lock')
            self.assertIn('ruff', str(ctx.exception))

    def test_offline_check_rejects_removed_direct_dependency(self):
        """批次 4：删除直接依赖但未重新生成 lock（清单仍含旧包）必须被拒绝。"""
        ruff = self.all_pins['ruff']
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            for name in ('requirements.txt', 'requirements-dev.txt', 'requirements.lock'):
                shutil.copyfile(ROOT / name, tmp_dir / name)
            dev = tmp_dir / 'requirements-dev.txt'
            original = dev.read_text(encoding='utf-8')
            pattern = re.compile(
                rf'(?m)^{re.escape("ruff")}=={re.escape(ruff)}[^\n]*\n?')
            updated, count = pattern.subn('', original, count=1)
            self.assertEqual(count, 1)
            dev.write_text(updated, encoding='utf-8')
            with self.assertRaises(gen_lock.LockError) as ctx:
                gen_lock.check_lock_matches_direct_pins(
                    dev, tmp_dir / 'requirements.lock')
            message = str(ctx.exception)
            self.assertIn('ruff', message)
            self.assertIn('直接依赖清单', message)
            self.assertIn('已移除', message)

    def test_offline_check_rejects_missing_or_unpinned_dependency(self):
        pyqt = self.all_pins['PyQt6']
        textual = self.all_pins['textual']
        manifest = gen_lock.DIRECT_MANIFEST_PREFIX + gen_lock.format_direct_manifest([
            ('PyQt6', pyqt, ''), ('textual', textual, ''),
        ])
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            lock = tmp_dir / 'requirements.lock'
            lock.write_text(
                manifest + '\n'
                f'PyQt6=={pyqt} \\\n    --hash=sha256:' + 'a' * 64 + '\n'
                f'textual=={textual} \\\n    --hash=sha256:' + 'b' * 64 + '\n',
                encoding='utf-8')
            missing = tmp_dir / 'missing.txt'
            missing.write_text(
                f'PyQt6=={pyqt}\ntextual=={textual}\nnewpkg==1.0.0\n', encoding='utf-8')
            with self.assertRaises(gen_lock.LockError) as ctx:
                gen_lock.check_lock_matches_direct_pins(missing, lock)
            self.assertIn('newpkg', str(ctx.exception))
            unpinned = tmp_dir / 'unpinned.txt'
            unpinned.write_text(f'PyQt6>={pyqt}\n', encoding='utf-8')
            with self.assertRaises(gen_lock.LockError) as ctx:
                gen_lock.check_lock_matches_direct_pins(unpinned, lock)
            self.assertIn('精确 pin', str(ctx.exception))
            absent = tmp_dir / 'absent.lock'
            with self.assertRaises(gen_lock.LockError):
                gen_lock.check_lock_matches_direct_pins(missing, absent)
            no_manifest = tmp_dir / 'no_manifest.lock'
            no_manifest.write_text(
                f'PyQt6=={pyqt} \\\n    --hash=sha256:' + 'a' * 64 + '\n',
                encoding='utf-8')
            with self.assertRaises(gen_lock.LockError) as ctx:
                gen_lock.check_lock_matches_direct_pins(missing, no_manifest)
            self.assertIn('直接依赖清单', str(ctx.exception))

    def test_offline_check_cli_exit_codes_without_network(self):
        pyqt = self.all_pins['PyQt6']
        bumped = _bumped_version(pyqt)
        with contextlib.redirect_stdout(io.StringIO()) as out:
            ok = gen_lock.main([
                '--check-direct',
                '--requirements', str(ROOT / 'requirements-dev.txt'),
                '--output', str(ROOT / 'requirements.lock'),
            ])
        self.assertEqual(ok, 0, out.getvalue())
        self.assertIn('一致', out.getvalue())
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            for name in ('requirements.txt', 'requirements-dev.txt', 'requirements.lock'):
                shutil.copyfile(ROOT / name, tmp_dir / name)
            req = tmp_dir / 'requirements.txt'
            req.write_text(
                req.read_text(encoding='utf-8').replace(
                    f'PyQt6=={pyqt}', f'PyQt6=={bumped}'),
                encoding='utf-8')
            with contextlib.redirect_stdout(io.StringIO()) as bad_out:
                bad = gen_lock.main([
                    '--check-direct',
                    '--requirements', str(tmp_dir / 'requirements-dev.txt'),
                    '--output', str(tmp_dir / 'requirements.lock'),
                ])
        self.assertEqual(bad, 1)
        self.assertIn('PyQt6', bad_out.getvalue())


# ---------------------------------------------------------------------------
# P2 #8 / #9 / #10：开发脚本与环境
# ---------------------------------------------------------------------------


class TestDevScriptsReview(unittest.TestCase):
    def test_probe_edit_is_parameterized_and_portable(self):
        source = _read(ROOT / 'scripts' / 'probe_edit.py')
        self.assertIn('--video', source)
        self.assertIn('argparse', source)
        self.assertIn('QFontDatabase.families()', source)
        self.assertNotIn('C:/Windows/Fonts', source)
        self.assertNotIn('打印服务', source)
        self.assertNotIn("Path.home() / 'Videos'", source)
        self.assertIn('mkdir(parents=True, exist_ok=True)', source)
        # 字体探测后不再硬编码字体文件 addApplicationFont
        self.assertNotIn('addApplicationFont', source)

    def test_gui_scripts_isolate_data_root(self):
        expected = "paths.override_data_root(ROOT / 'tmp' / 'inspect' / 'data')"
        for relative in ('scripts/check_convert.py', 'scripts/check_edit_export.py',
                         'scripts/verify_features.py'):
            with self.subTest(script=relative):
                source = _read(ROOT / relative)
                self.assertIn('from core import paths', source)
                self.assertIn(expected, source)
                main_at = source.index('def main')
                override_at = source.index('override_data_root')
                app_at = source.index('QApplication.instance()')
                self.assertLess(main_at, override_at)
                self.assertLess(override_at, app_at,
                                '必须在构造 QApplication / MainWindow 之前隔离数据根')

    def test_capture_background_is_parameterized(self):
        """自定义背景截图脚本要能换壁纸、能选输出目录，且不写死个人路径。"""
        source = _read(ROOT / 'scripts' / 'capture_background.py')
        self.assertIn('--wallpaper', source)
        self.assertIn('--out', source)
        self.assertIn("'tmp' / 'inspect' / 'data'", source,
                      '构造 MainWindow 前必须把数据根隔离到 tmp/inspect/data')
        self.assertNotIn("QT_QPA_PLATFORM', 'windows'", source,
                         '不得把跨平台截图脚本强制到 Windows 平台插件')
        for forbidden in ('C:\\Users', 'C:/Users', 'Desktop', 'angel-beats'):
            self.assertNotIn(forbidden, source, f'不得写死个人路径: {forbidden}')

    def test_e2e_sequence_smoke_is_portable(self):
        """序列冒烟脚本：素材可替换、总目录可覆盖、数据根隔离、无写死路径。"""
        source = _read(ROOT / 'scripts' / 'e2e_sequence_smoke.py')
        for flag in ('--video', '--cut', '--out', '--sweep'):
            self.assertIn(flag, source)
        self.assertIn("paths.override_data_root(paths.program_dir() / 'tmp' / 'e2e-data')",
                      source, '必须与 e2e_smoke.py 同根隔离运行时数据')
        for forbidden in ('C:\\Users', 'C:/Users', 'qa-split', 'MIKU'):
            self.assertNotIn(forbidden, source, f'不得绑定本机路径 / 素材: {forbidden}')

    def test_verify_release_has_no_pinned_version(self):
        """发版校验脚本不能写死版本号（曾写死 v5.6.6 / 当前 5.6.5）。"""
        source = _read(ROOT / 'scripts' / 'verify_release.py')
        self.assertIn('--tag', source)
        self.assertIn('--previous', source)
        self.assertIn('APP_VERSION', source, '默认 tag 应取 core.constants.APP_VERSION')
        self.assertNotRegex(source, r"v5\.\d+\.\d+['\"]",
                            '不得出现写死的具体版本 tag')

    def test_archived_review_docs_are_linked_not_tmp(self):
        """审查文档归档在 docs/reviews/；不得再指向 gitignored 的 tmp/review-fixes。"""
        reviews = ROOT / 'docs' / 'reviews'
        for name in ('2026-12-21-audit.md', '2026-12-21-audit-README.md',
                     '2026-12-21-audit-gui.md', '2026-12-21-audit-build.md'):
            with self.subTest(doc=name):
                self.assertTrue((reviews / name).is_file(), f'缺少归档文档 {name}')
        for relative in ('build_installer.py', 'tests/test_review_gui.py',
                         'tests/test_review_tui.py', 'tests/test_review_updater.py'):
            with self.subTest(file=relative):
                self.assertNotIn('tmp/review-fixes', _read(ROOT / relative),
                                 'tmp/ 被 gitignore，引用会在 clone 后悬空')

    def test_gitignore_covers_tool_leftovers(self):
        lines = [line.strip() for line in _read(ROOT / '.gitignore').splitlines()]
        self.assertIn('undefined/', lines)
        self.assertIn('.pi/', lines)
        if shutil.which('git'):
            result = subprocess.run(
                ['git', 'check-ignore', '-q', '--no-index',
                 'undefined/.pi/agent/pi-tui-image-fix.log'],
                cwd=str(ROOT), capture_output=True, text=True, timeout=15,
                **pc.no_window_kwargs())
            self.assertEqual(result.returncode, 0,
                             'undefined/.pi 日志必须被 .gitignore 忽略')


if __name__ == '__main__':
    unittest.main()
