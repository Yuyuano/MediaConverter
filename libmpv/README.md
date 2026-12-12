# libmpv 预览运行库（可选）

视频剪辑页的实时预览需要 **libmpv**。仓库不提交第三方二进制；源码运行与打包
按下面两种方式提供运行库：

## 1. 源码运行

Windows 需要 `libmpv-2.dll`（或 `mpv-2.dll` / `mpv-1.dll`）。把它放到：

- **本目录（推荐）**：`preview_pipeline` 在常规 `import mpv` 失败后，会临时让
  `ctypes.util.find_library('mpv')` 指向本目录里的运行库再重试（进程内、import
  完成后立即还原，不改 PATH）；也可用环境变量 `MEDIACONVERTER_MPV_LIB` 指定路径。
- 系统 `PATH` 中的某个目录，或与项目 venv 的 `site-packages\mpv.py` 同目录。

`python-mpv` 在 **import 期**加载运行库；缺失时剪辑页显示中文提示，参数编辑与
导出不受影响（不会影响其它功能）。

## 2. 打包（Full 变体）

把运行库放进本目录（`libmpv/`），`python build.py --ui gui --variant full` 会自动
`--add-binary` 到包根（`python-mpv` 在 `mpv.py` 同目录找 DLL，用于 PyInstaller 的
`_MEIPASS`）：

```text
libmpv/
├── libmpv-2.dll        # Windows（必选）
├── opengl32sw.dll      # Windows 无 GPU / 软件 OpenGL 时的兜底（可选）
├── libmpv.so*          # Linux（AppImage 需内置）
└── libmpv.dylib        # macOS（dmg 需内置）
```

目录不存在时打包不会失败，只是剪辑页降级为「无预览」。

## 获取与许可

- Windows：`github.com/shinchiro/mpv-winbuild-cmake` 的 `mpv-dev-x86_64-*.7z`
  里的 `libmpv-2.dll`（SourceForge `mpv-player-windows` 为镜像）。
- `python-mpv`：GPLv2+ or LGPLv2.1+；mpv/libmpv 本体默认 GPLv2+，与本项目 GPLv3
  兼容。对外分发 Full 包时请随附 GPL 许可证文本与 mpv 源码获取方式。

> 本目录除本 README 外的文件都应被 `.gitignore` 忽略（见根 `.gitignore`）。
