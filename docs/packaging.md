# EXE 打包、部署、升级与卸载（P11）

采用 PyInstaller **onedir** 模式：启动比 onefile 快，程序资源与可写数据分离，升级只替换程序目录。同一 `StandardRPA.exe`：

- 无参数双击 → 启动 GUI（自动隐藏仅属于本进程的控制台窗口；从终端启动时保留终端输出）。
- 带子命令 → 走统一 CLI，如 `StandardRPA.exe --version`、`StandardRPA.exe doctor`、`StandardRPA.exe daily --help`、`StandardRPA.exe run-schedule --id daily`。

## 1. 目录与数据分离

| 内容 | 开发环境 | 打包后 |
| --- | --- | --- |
| 程序文件 | 仓库目录 + `.venv` | 安装目录，默认 `%LOCALAPPDATA%\Programs\StandardRPA`（`StandardRPA.exe` + `_internal\`） |
| 默认业务配置模板 | `config/settings.yaml` | 打包在 `_internal\config\settings.yaml`；首次初始化复制到数据目录 `config\settings.yaml`，优先读取数据目录版本 |
| 密钥 `.env` | 仓库根 `.env` | 数据目录 `.env`（只随分发 `.env.example` 模板，不含真实密钥） |
| SQLite / 登录态 / 日志 / 下载 / 备份 | 仓库 `.cache/`、`logs/`、`downloads/`、`backups/` | 数据目录下同名子目录，默认 `%LOCALAPPDATA%\StandardRPA`，可用环境变量 `STANDARD_RPA_HOME` 覆盖 |
| Chromium 运行资源 | `.venv` Playwright 安装 + 用户缓存 | Playwright driver 随 EXE 打包；Chromium 浏览器由 `StandardRPA.exe install-browser` 安装到用户缓存 `%LOCALAPPDATA%\ms-playwright`（不依赖开发机 Python，不塞入程序目录，升级保留） |

- 不依赖开发机 Python 虚拟环境，不硬编码开发机绝对路径；支持中文目录和含空格路径（Python/PowerShell 参数均按数组/带引号路径传递）。
- 安装到当前用户 `LocalAppData`，普通用户可完成构建产物安装、配置、运行、开机启动；仅当任务需要额外权限时才需要管理员。
- 打包不包含 `.env`、真实密钥、登录态 `.cache/state.json`、日志、下载、本地数据库或 `docs/rpa-source`；构建脚本会扫描分发目录并在发现禁止文件时失败。

## 2. 构建（Windows）

前置：Windows 10/11 x64、uv 可用（见部署文档）、能访问依赖源。构建脚本会安装 `gui / scheduler / build` 可选依赖。

```powershell
.\scripts\build_exe.ps1
# 或跳过 uv sync：
.\scripts\build_exe.ps1 -SkipSync
```

等价命令：

```powershell
uv sync --extra gui --extra scheduler --extra build
uv run --no-sync pyinstaller --noconfirm --clean packaging\StandardRPA.spec
```

产物：`dist\StandardRPA\StandardRPA.exe` + `dist\StandardRPA\_internal\`（本次实测约 238 MB，含 PySide6 与 Playwright driver/node.exe）。

PyInstaller 配置 `packaging/StandardRPA.spec`：

- 入口 `app/entry.py`；`console=True`（同一程序支持 CLI 输出，GUI 双击时按控制台独占检测隐藏窗口）。
- 数据文件：`config/settings.yaml`、`.env.example` 模板、`app/gui/styles/theme.qss`、`app/gui/assets/*.svg`、`collect_data_files("playwright")`（driver/cli.js/node.exe）。
- 隐藏导入：pywin32 COM（`pythoncom`、`pywintypes`、`win32api`、`winreg`、`win32com.*`）。
- 排除 `tkinter`、`pytest` 及未使用的 PySide6 大模块（WebEngine/Qml/Quick/Pdf/Multimedia 等）。
- 构建后脚本检查禁止文件（`.env`、`state.json`、`state.db`、`.cache`、`logs`、`downloads`、`backups`）。

## 3. 初始化安装 / 部署

```powershell
.\scripts\init_install.ps1
# 可选参数：
# -SourceDir "D:\build\StandardRPA" -InstallDir "D:\Apps\StandardRPA" -DataDir "D:\Data\StandardRPA"
# -SkipBrowser  跳过 Chromium 安装（离线或稍后执行）
# -CreateDesktopShortcut  创建桌面快捷方式
```

脚本行为：

1. 复制程序目录到安装目录（默认 `%LOCALAPPDATA%\Programs\StandardRPA`）。
2. 创建独立数据目录及 `config / logs / downloads / downloads\monthly / .cache / backups`。
3. 仅当缺失时复制 `settings.yaml` 与 `.env` 模板（升级不覆盖已有配置和密钥）。
4. 设置当前用户环境变量 `STANDARD_RPA_HOME` 指向数据目录，使 GUI、任务计划和手动 CLI 使用同一份数据。
5. 运行 `StandardRPA.exe --version` 自检。
6. 运行 `StandardRPA.exe install-browser` 安装/更新 Playwright Chromium 到用户缓存，并执行 `StandardRPA.exe browser-check` 验证 Chromium 可实际启动。
7. 之后编辑数据目录下 `.env` 填入真实凭据；`StandardRPA.exe doctor` 自检。

离线部署：可在有网机器上构建并运行一次 `install-browser`，把 `%LOCALAPPDATA%\ms-playwright` 复制到目标机器相同位置（或统一设置 `PLAYWRIGHT_BROWSERS_PATH`），目标安装时加 `-SkipBrowser`。

非管理员：默认安装路径和 `HKCU` 开机启动项均不需要管理员。Windows 计划任务以当前用户 Limited 权限注册。

## 4. 首次使用与 CLI

```powershell
# 双击
%LOCALAPPDATA%\Programs\StandardRPA\StandardRPA.exe

# 命令行（与 GUI 共用同一套参数）
& "$env:LOCALAPPDATA\Programs\StandardRPA\StandardRPA.exe" --version
& "$env:LOCALAPPDATA\Programs\StandardRPA\StandardRPA.exe" daily --help
& "$env:LOCALAPPDATA\Programs\StandardRPA\StandardRPA.exe" schedule --json
& "$env:LOCALAPPDATA\Programs\StandardRPA\StandardRPA.exe" browser-check
& "$env:LOCALAPPDATA\Programs\StandardRPA\StandardRPA.exe" run-schedule --id daily
```

Windows 计划任务由 GUI 开关/保存时自动注册与更新，动作固定为：

```text
<安装目录>\StandardRPA.exe run-schedule --id daily
<安装目录>\StandardRPA.exe run-schedule --id monthly
```

业务参数在 GUI 参数弹窗修改，不需要重建计划任务。

## 5. 升级说明

1. 关闭正在运行的 StandardRPA GUI（若有正在执行的任务，等待完成或确认停止）。
2. 重新构建或获取新的 `dist\StandardRPA`。
3. 重新运行 `.\scripts\init_install.ps1 -SkipBrowser`（或把新的 `StandardRPA` 内容覆盖安装目录）。
   - 程序文件被替换；数据目录 `config/settings.yaml`、`.env`、SQLite、日志、下载、备份保持不变。
   - 已有计划配置保存在 SQLite；若安装目录/程序路径不变，Windows 任务动作保持有效；若移动了安装目录，打开 GUI 设置点「修复调度」或运行 `StandardRPA.exe schedule --repair`。
4. 如新版本含新的数据库迁移，首次启动自动按 `PRAGMA user_version` 迁移，迁移前生成 `state.db.bak.v<旧版本>`。
5. 运行 `StandardRPA.exe --version` 与 `StandardRPA.exe doctor` 验证；必要时查看 `logs/YYYYMMDD.log`。

不要删除数据目录来“清理升级问题”；如需回滚数据库，使用 `backup` / `restore --from ... --confirm`。

## 6. 调度修复说明

- GUI「系统设置 → 高级设置 → 修复调度」或 CLI `StandardRPA.exe schedule --repair` 会以 SQLite 配置为准：
  - 已启用计划：按当前安装路径重新注册 `StandardRPA-Schedule-Daily/Monthly`；
  - 已停用计划：删除同名 StandardRPA 自有残留任务；
  - 修复失败返回真实 COM 错误（权限、服务不可用等）。
- 安装目录迁移后先修复调度，再在 GUI 核对下次执行时间。
- 仅检查不修改：`StandardRPA.exe schedule` 或 `schedule --json`。

## 7. 卸载清理

```powershell
# 默认保留数据目录（便于重装/备份）
.\scripts\uninstall.ps1

# 同时清理数据目录（配置、日志、数据库、下载、备份）
.\scripts\uninstall.ps1 -PurgeData

# 自定义目录示例
.\scripts\uninstall.ps1 -InstallDir "D:\Apps\StandardRPA" -DataDir "D:\Data\StandardRPA"
```

执行内容：

1. 删除 `StandardRPA-Schedule-Daily`、`StandardRPA-Schedule-Monthly` 以及兼容旧脚本的 `StandardRPA-Daily` 计划任务（存在才删，失败给出警告）。
2. 删除当前用户 `HKCU\...\Run` 下 `StandardRPA` 开机启动项。
3. 删除程序安装目录（带路径安全校验，拒绝根目录）。
4. 默认保留数据目录；仅 `-PurgeData` 时删除并清理用户环境变量 `STANDARD_RPA_HOME`。
5. 不自动删除共享的 `%LOCALAPPDATA%\ms-playwright` 浏览器缓存；确认无其他 Playwright 程序使用后可手动删除。

## 8. 已知限制与打包待实机验证

- 已实际完成：PyInstaller onedir 构建（238 MB）、禁止文件扫描、`StandardRPA.exe --version/--help/schedule --json` 冒烟、离线数据目录创建、无头 GUI 启动存活检查（`QT_QPA_PLATFORM=offscreen`）。
- 构建产物未在干净的全新 Windows 用户机器上验证（本机已有 uv/Playwright 缓存）；以下需实机验收：
  - 无 Python/uv 的干净机器上运行 `init_install.ps1` 与 `install-browser`；
  - 中文/带空格安装路径与数据目录；
  - 双击启动时控制台窗口隐藏行为与桌面快捷方式；
  - 非管理员用户注册/删除 Windows 计划任务与开机启动项；
  - 打包 EXE 在真实 Windows 计划任务中的 GUI/无头执行与日志输出。
