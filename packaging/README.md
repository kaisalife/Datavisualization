# DataVisual 打包

目标：给最终用户一个安装包，双击安装后从 `launch.vbs` 启动，不需要安装
Python、Rust、Node.js，也不需要手动开两个进程。

## 前置条件（只对打包机器）

- Windows x64
- 项目根目录已有可用的 `.venv`
- Rust GNU 工具链（当前项目验证过的构建方式）
- [Inno Setup 6 或 7](https://jrsoftware.org/isinfo.php)（安装后 `ISCC.exe` 在默认目录即可）
- 打包机器已安装 Windows App Runtime 1.8（或脚本支持的 1.7/2）

## 一键打包

```powershell
powershell -ExecutionPolicy Bypass -File packaging\build_release.ps1
```

也可以在打包时指定默认安装目录和数据/缓存目录：

```powershell
powershell -ExecutionPolicy Bypass -File packaging\build_release.ps1 `
  -InstallDir "D:\Apps\DataVisual" `
  -DataDir "D:\DataVisualData"
```

安装器仍会显示目录选择页，用户可以在安装时改成自己的路径；数据目录会写入
安装目录下的 `data-root.txt`，后端启动时统一使用它。

静默安装也可以覆盖数据目录：

```powershell
DataVisual-Setup-0.1.0.exe /VERYSILENT /SUPPRESSMSGBOXES /NORESTART /SP- `
  /DIR="D:\Apps\DataVisual" /DATA="D:\DataVisualData"
```

桌面版本默认只监听 `127.0.0.1:5000`，不会触发 Windows 防火墙首次联网提示。

产物：

```
dist/
├── installer/
│   └── DataVisual-Setup-0.1.0.exe
└── release/
    ├── datavisual-winui.exe
    ├── Microsoft.WindowsAppRuntime.dll
    ├── ...（Windows App Runtime 最小文件）
    ├── launch.vbs / launch.ps1
    └── backend/
        ├── python/           # 便携 Python
        ├── site-packages/    # 当前 .venv 的运行依赖
        ├── app/              # Flask 项目源码、skills、RAG 数据、echarts 资产
        └── launch.py
```

## 安装后的运行方式

- 桌面/开始菜单快捷方式指向 `launch.vbs`。
- `launch.vbs` 启动隐藏的 `launch.ps1`；后者启动内置后端，等待
  `http://127.0.0.1:5000/api/health` 就绪，再打开 WinUI。
- 关闭前端时，launcher 会停止本次启动的后端；如果检测到已有后端在运行，
  则直接复用，不会误杀外部进程。
- 数据/缓存统一放在安装器写入的 `data-root.txt` 目录；如果直接在便携目录运行而没有
  这个文件，默认使用 `data/`。上传、数据集、图表、trace、会话数据库、视觉缓存、
  文本缓存和 echarts 缓存都会跟随这个目录。
- 首次启动的模型配置和使用引导在前端里完成，不需要改 `.env`。

## 当前打包的取舍

- `site-packages` 复制自本机 `.venv`，体积较大（当前约 2.1GB），安装包会明显
  大于普通桌面应用。若要控制体积，下一步可拆成 `Lite`（不内置 torch/RAG）
  和 `Full` 两个包。
- 默认不把 Qwen embedding 模型放进安装包；缺少模型时 RAG 会降级，普通图表生成
  仍可用。需要完整知识库时，把模型放到 `backend/app/RAG/models` 并在 `.env`
  配置 `QWEN_EMBEDDING_PATH`。
- 便携 Python 使用当前 `.venv` 的 `sys.base_prefix`；正式发布建议在干净的
  Python 3.12 x64 环境重新打一次，避免把开发机上的额外包带进安装包。
- Inno Setup 未安装时，`build_release.ps1` 仍会生成 `dist/release`，只是不编译
  `Setup.exe`。

## 验证安装包

1. 在干净 Windows 10/11 x64 上安装（建议非开发机）。
2. 双击快捷方式，应看到启动小窗；首次后端冷启动约 30–60 秒。
3. 前端首次启动自动弹出 4 步引导：模型 → 数据 → 需求 → 查看/优化。
4. 配置 DeepSeek 官方时只填 API Key；自定义接口填 URL/模型/Key。
5. 关闭引导后，顶部 `?` 可再次打开；引导不会再自动弹出。
6. 用示例数据生成一张图，确认图表、资产、导出链路正常。
