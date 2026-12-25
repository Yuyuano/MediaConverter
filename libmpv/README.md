# libmpv 预览运行库（Windows GUI 内置）

视频剪辑页的实时预览需要 **libmpv**。仓库**不提交**第三方二进制（`.gitignore`
忽略 `libmpv/*`，只提交本 README）；官方 Windows 发布包由 CI 自动获取固定版本，
GUI 的 **Slim 与 Full 都内置**。

## 内置规则

| 产物 | 是否内置 libmpv |
|---|---|
| Windows GUI Slim / Full | ✅ 只要 `libmpv/` 有运行库就内置（`build.py` 自动 `--add-binary`） |
| Windows TUI Slim / Full | ❌ TUI 没有预览，永远不内置 |
| Linux / macOS 发布包 | ❌ 当前流水线只构建 Slim 且不自动下载；需要内置时手动放入 `libmpv/` 再打包 |

`libmpv/` 目录不存在或为空**不会阻断打包**，运行时剪辑页自动降级为
「无预览但可编辑 / 导出」。

## 官方固定版本（CI 使用）

`scripts/fetch_libmpv.py` 的常量与下表一一对应（发布前请勿改成 latest）：

| 项 | 值 |
|---|---|
| 构建 | shinchiro `mpv-winbuild-cmake` `20261108-git-55d3feb45c` |
| mpv 版本 | `v0.42.0-5-g55d3feb45`（与 `libmpv-2.dll` FileVersion 一致） |
| 下载 URL | <https://sourceforge.net/projects/mpv-player-windows/files/libmpv/mpv-dev-x86_64-20261108-git-55d3feb45c.7z/download> |
| 压缩包 SHA256 | `7c147cb7ceaba717414e782ef4398de728f679db6e86daaa8aeb175670cb7994` |
| 压缩包大小 | 31,733,282 字节（约 30.3 MiB） |
| 解压后 `libmpv-2.dll` | 约 116 MiB（脚本只做「≥ 50 MiB」下限校验，不钉精确字节数，避免上游重打包导致文档漂移） |
| 许可证 | `LICENSE.GPL`（GPLv2 全文，SHA256 `edaef632cbb643e4e7a221717a6c441a4c1a7c918e6e4d56debc3d8739b233f6`）、`Copyright`（SHA256 `bfe9ee4cceabcb8ecbfadf208d04156f73d801e6a57369a5606bb8341e204a23`），均 pin 到 mpv 提交 `55d3feb45c` |

> 该 SHA256 已用两重来源核对：SourceForge 实际下载 + 同名 GitHub release 资产
> 公布的 sha256 digest。上游 `mpv-dev` 7z 只含 `libmpv-2.dll` / 导入库 / 头文件，
> **不含 LICENSE 文本**，所以脚本另外按固定 URL 下载并校验许可证。

## 获取 / 更新

CI（`.github/workflows/release.yml` 的 Windows build job）在
`python build.py --ui both --variant both` **之前**运行：

```powershell
python scripts/fetch_libmpv.py --dest libmpv
```

流程：下载 → SHA256 校验 → 用 7-Zip 解压（`7z` / `7zr` / `py7zr` 依次尝试；
Windows runner 自带 `7z.exe`，本机没有 7-Zip 时需先安装）→ 只把
`libmpv-2.dll`、`LICENSE*`、`README*` 复制到 `libmpv/` → 清理临时压缩包与解压
目录。任一步失败返回非 0，workflow 用 `::error::` 报错并让 job 失败（不会产出
没有预览的 Windows GUI 发布包）。

手动操作同一套流程：

```powershell
.venv\Scripts\python scripts\fetch_libmpv.py              # 默认写入 libmpv/
.venv\Scripts\python scripts\fetch_libmpv.py --check      # 只校验 URL 可达 + 打印固定常量（不下载）
.venv\Scripts\python scripts\fetch_libmpv.py --sha256 path\to\mpv-dev-x86_64-*.7z   # 维护 SHA256 常量
```

更新版本：改 `scripts/fetch_libmpv.py` 的 `LIBMPV_*` / `LICENSE_FILES` 常量 →
用 `--sha256` 算出新哈希 → 同步本 README 表格 → 跑
`tests/test_fetch_libmpv.py`（只校验格式与行为，不联网）。

也可以手工下载并解压同一个 7z，把 `libmpv-2.dll`（必需）与许可证文本放进本目录。
目录内容约定：

```text
libmpv/
├── README.md           # 本文件（唯一提交进仓库的文件）
├── libmpv-2.dll        # Windows 运行库（CI / 手动放入，不提交）
├── LICENSE.GPL         # mpv GPLv2 全文（CI 自动获取；GUI 发布包随附）
├── Copyright           # mpv 版权声明（CI 自动获取；GUI 发布包随附）
├── README.upstream.md  # 上游 mpv 的 README（CI 获取时重命名，避免覆盖本文件）
├── opengl32sw.dll      # 可选：无 GPU / 软件 OpenGL 兜底，同样会被内置
├── libmpv.so*          # 可选：Linux（手动打包时使用）
└── libmpv.dylib        # 可选：macOS（手动打包时使用）
```

## 源码运行

Windows 需要 `libmpv-2.dll`。把它放进：

- **本目录（推荐）**：`preview_pipeline` 在常规 `import mpv` 失败后，会临时让
  `ctypes.util.find_library('mpv')` 指向本目录里的运行库再重试（进程内、import
  完成后立即还原，不改 PATH）；也可用环境变量 `MEDIACONVERTER_MPV_LIB` 指定路径。
- 系统 `PATH` 中的某个目录，或与项目 venv 的 `site-packages\mpv.py` 同目录。

`python-mpv` 在 **import 期**加载运行库；缺失时剪辑页显示中文提示，参数编辑与
导出不受影响（不会影响其它功能）。

## 许可证

- libmpv / mpv 本体为 **GPLv2+**；本项目 GPLv3，兼容。
- `scripts/fetch_libmpv.py` 固定获取 `LICENSE.GPL`（GPLv2 全文）与 `Copyright`；
  `build.py` 会把它们复制进 GUI 产物目录（macOS `.app` 为
  `Contents/Resources/`），与项目 `LICENSE`（GPLv3）一起随包分发。
- 源码获取：<https://github.com/mpv-player/mpv>（对应提交 `55d3feb45c`）；
  构建脚本：<https://github.com/shinchiro/mpv-winbuild-cmake>。

> 本目录除本 README 外的文件都应被 `.gitignore` 忽略（见根 `.gitignore`）。
