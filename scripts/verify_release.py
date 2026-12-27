#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""发版后校验：Release 是否创建、资产是否齐全、CI 是否绿、更新检查能否看到新版本。

``scripts/release_notes.py`` 负责**生成** Release 正文，本脚本负责「推完 tag 之后
回头确认线上结果对」——两者合起来才是完整的发版闭环。检查项：

1. Release 存在，tag / 预发布 / 草稿状态符合预期；
2. 资产齐全（便携版 zip、安装包 setup.exe、``SHA256SUMS.txt``）且体积合理；
3. 说明正文非空、第一行是标题；
4. 最近的 GitHub Actions 运行结论（可选，需要 ``gh`` 或 API 配额）；
5. ``core.updater.check_for_update(<上一版本>)`` 能看到当前版本（升级路径可用）。

用法::

    python scripts/verify_release.py                       # 校验 APP_VERSION 对应 tag
    python scripts/verify_release.py --tag v5.7.7
    python scripts/verify_release.py --tag v5.7.7 --previous 5.7.6
    python scripts/verify_release.py --tag v5.7.7 --skip-runs

退出码 0 表示全部通过，1 表示有失败项（逐条打印）。

注意：只读 GitHub 公开 API，不需要 token；未登录时每小时约 60 次配额，
被限流会打印提示而不是误判为失败。
"""
import argparse
import json
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Optional

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.constants import APP_REPO_NAME, APP_REPO_OWNER, APP_VERSION  # noqa: E402

API_ROOT = f'https://api.github.com/repos/{APP_REPO_OWNER}/{APP_REPO_NAME}'
USER_AGENT = f'MediaConverter/{APP_VERSION}'

#: 便携版 / 安装包 / 校验值，缺任一都说明发版产物不完整
REQUIRED_ASSET_HINTS = (
    ('便携版（full）', lambda name: name.startswith('MediaConverter-')
     and name.endswith('-full.zip')),
    ('便携版（slim）', lambda name: name.startswith('MediaConverter-')
     and name.endswith('-slim.zip')),
    ('安装包', lambda name: name.endswith('-setup.exe')),
    ('校验值', lambda name: name == 'SHA256SUMS.txt'),
)

FAILED: list[str] = []


def _prepare_stdio() -> None:
    """标准输出切成 UTF-8 且永不因编码崩溃（Windows 控制台默认 cp936）。"""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, 'reconfigure', None)
        if not callable(reconfigure):
            continue
        try:
            reconfigure(encoding='utf-8', errors='replace')
        except (AttributeError, OSError, ValueError):
            pass


def check(name: str, ok: bool, detail: str = '') -> bool:
    """打印一条检查结果并记录失败项。"""
    mark = 'PASS' if ok else 'FAIL'
    print(f'[{mark}] {name}' + (f' — {detail}' if detail else ''))
    if not ok:
        FAILED.append(name)
    return bool(ok)


def _get_json(url: str, timeout: float = 25.0) -> Optional[dict]:
    """GET 一个 GitHub API 端点；404 / 限流 / 网络错误返回 None 并打印原因。"""
    request = urllib.request.Request(url, headers={
        'User-Agent': USER_AGENT,
        'Accept': 'application/vnd.github+json',
    })
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.load(response)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            print(f'  未找到: {url}')
        elif exc.code in (403, 429):
            print(f'  GitHub API 限流（{exc.code}），稍后重试或设置 GH_TOKEN')
        else:
            print(f'  HTTP {exc.code}: {exc.reason}')
        return None
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError,
            OSError) as exc:
        print(f'  请求失败: {exc}')
        return None


def fetch_release(tag: str, timeout: float = 25.0) -> Optional[dict]:
    """取指定 tag 的 Release（``tag`` 可带或不带 ``v`` 前缀）。"""
    normalized = tag if tag.startswith('v') else f'v{tag}'
    return _get_json(f'{API_ROOT}/releases/tags/{normalized}', timeout)


def verify_assets(release: dict) -> None:
    """资产齐全 + 体积合理 + 有校验值。"""
    assets = release.get('assets') or []
    names = [str(asset.get('name') or '') for asset in assets]
    print(f'  资产 {len(assets)} 个:')
    for asset in assets:
        size = int(asset.get('size') or 0)
        # 校验值只有几 KB，按 MB 显示会变成「0.0 MB」看着像空文件
        shown = f'{size / 1024:7.1f} KB' if size < 1024 * 100 else f'{size / 1024 / 1024:7.1f} MB'
        print(f'    - {str(asset.get("name") or ""):<46} {shown}')

    for label, predicate in REQUIRED_ASSET_HINTS:
        matched = [name for name in names if predicate(name)]
        check(f'资产存在：{label}', bool(matched),
              matched[0] if matched else '缺失')
    # 体积为 0 通常意味着上传中断（GitHub 会保留 0 字节资产）
    empty = [asset.get('name') for asset in assets
             if int(asset.get('size') or 0) == 0]
    check('资产体积均大于 0', not empty, '；'.join(map(str, empty)))


def verify_body(release: dict) -> None:
    """说明正文非空且第一行是标题（``scripts/release_notes.py`` 的产物）。"""
    body = (release.get('body') or '').strip()
    first_line = body.splitlines()[0].strip() if body else ''
    check('Release 说明非空', bool(body), f'{len(body)} 字符')
    check('说明第一行是标题', first_line.startswith('# '),
          first_line[:80] or '(空)')


def verify_state(release: dict, tag: str) -> None:
    """tag / 草稿 / 预发布状态符合发版预期。"""
    expected = tag if tag.startswith('v') else f'v{tag}'
    check('tag 名称一致', release.get('tag_name') == expected,
          f'{release.get("tag_name")}（期望 {expected}）')
    check('不是草稿', not release.get('draft'), f'draft={release.get("draft")}')
    check('不是预发布', not release.get('prerelease'),
          f'prerelease={release.get("prerelease")}')
    check('有发布时间', bool(release.get('published_at')),
          str(release.get('published_at')))


def verify_runs(limit: int = 4) -> None:
    """最近若干次 Actions 运行：只报告结论，不把「仍在跑」当失败。"""
    payload = _get_json(f'{API_ROOT}/actions/runs?per_page={limit}')
    if payload is None:
        print('  跳过 CI 状态检查（API 不可用）')
        return
    runs = payload.get('workflow_runs') or []
    if not runs:
        print('  没有可用的 workflow 运行记录')
        return
    print('  最近运行:')
    failures = []
    for run in runs:
        conclusion = run.get('conclusion') or '-'
        print(f"    - {str(run.get('name')):<10} {str(run.get('head_branch')):<12} "
              f"{str(run.get('status')):<12} {conclusion}")
        if run.get('status') == 'completed' and conclusion == 'failure':
            failures.append(str(run.get('name')))
    check('最近运行无失败', not failures, '；'.join(failures))


def verify_update_check(previous: str) -> None:
    """``check_for_update(<上一版本>)`` 必须能看到新版本（升级路径可用）。"""
    from core import updater

    result = updater.check_for_update(previous)
    detail = (f'ok={result.ok} latest={result.latest_version} '
              f'update_available={result.update_available}')
    if not result.ok:
        detail += f' message={getattr(result, "message", "")}'
    check(f'更新检查（当前 {previous}）', result.ok and result.update_available,
          detail)


def parse_args(argv=None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description='发版后 Release / CI / 升级检查')
    parser.add_argument('--tag', default=f'v{APP_VERSION}',
                        help='要校验的 tag（默认 v<APP_VERSION>）')
    parser.add_argument('--previous', default='',
                        help='用于模拟「旧版本检查更新」的版本号（缺省时尝试上一个 tag）')
    parser.add_argument('--skip-runs', dest='skip_runs', action='store_true',
                        help='跳过 Actions 运行状态检查')
    parser.add_argument('--skip-update', dest='skip_update', action='store_true',
                        help='跳过 check_for_update 检查')
    return parser.parse_args(argv)


def main(argv=None) -> int:
    _prepare_stdio()
    args = parse_args(argv)
    print('=' * 70)
    print(f'发版校验：{args.tag}')
    print('=' * 70)

    release = fetch_release(args.tag)
    if release is None:
        check(f'Release 存在（{args.tag}）', False,
              '见上方原因；若确实未发布，请先推 tag 触发 release.yml')
        return 1
    check(f'Release 存在（{args.tag}）', True, str(release.get('name') or ''))

    print('\n[状态]')
    verify_state(release, args.tag)
    print('\n[资产]')
    verify_assets(release)
    print('\n[说明]')
    verify_body(release)

    if not args.skip_runs:
        print('\n[CI]')
        verify_runs()

    if not args.skip_update:
        print('\n[升级路径]')
        previous = args.previous
        if not previous:
            # 缺省用 tags 列表里紧邻的上一个版本
            tags = _get_json(f'{API_ROOT}/tags?per_page=4') or {}
            names = [str(item.get('name')) for item in tags if item.get('name')]
            current = args.tag if args.tag.startswith('v') else f'v{args.tag}'
            candidates = [name for name in names if name != current]
            previous = candidates[0].lstrip('v') if candidates else ''
        if previous:
            verify_update_check(previous)
        else:
            print('  跳过：拿不到上一版本号，可用 --previous 指定')

    print('-' * 70)
    if FAILED:
        print(f'失败 {len(FAILED)} 项: ' + '；'.join(FAILED))
        return 1
    print('全部检查通过')
    return 0


if __name__ == '__main__':
    sys.exit(main())
