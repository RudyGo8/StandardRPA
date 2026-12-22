# 部署与运行

本文面向 Windows 10/11，所有命令均在 **Windows PowerShell 5.1** 中执行。项目是“按需启动”的一次性任务：没有 Web 服务、外部数据库服务和常驻进程（本地状态使用 SQLite 文件 `.cache/state.db`），每天由任务计划触发，执行完立即退出。

## 1. 环境要求

| 项目 | 要求 |
| --- | --- |
| 操作系统 | Windows 10/11 x64 |
| PowerShell | Windows PowerShell 5.1（系统自带） |
| Python | 3.12，由 uv 按 `.python-version` 自动准备，无需单独安装 |
| uv | 优先在 PATH 中；本机固定安装在 `E:\Tools\uv-env\Scripts\uv.exe` |
| 浏览器 | Playwright Chromium，首次部署时安装 |
| 网络 | 可访问标准网站、`open.feishu.cn`、`dashscope.aliyuncs.com` |
| 飞书 | 自建应用对目标多维表格有读写权限，并已配置群机器人 Webhook |
| 计划任务 | 以当前用户交互式运行，触发时该用户需已登录 |

确认 uv 是否可用：

```powershell
Get-Command uv
uv --version
```

如果 PATH 中没有 uv，后续命令里的 `uv` 替换为：

```powershell
& "E:\Tools\uv-env\Scripts\uv.exe" --version
```

`scripts\run_daily.ps1` 已内置同样的回退逻辑：先找 PATH，再找 `E:\Tools\uv-env\Scripts\uv.exe`。

## 2. 首次部署

### 2.1 获取代码

```powershell
git clone <仓库地址> F:\work\StandardRPA
Set-Location F:\work\StandardRPA
```

把 `<仓库地址>` 换成实际 Git 地址；代码已存在时直接 `Set-Location F:\work\StandardRPA`。

### 2.2 安装依赖

```powershell
Set-Location F:\work\StandardRPA
uv sync
```

`uv sync` 会创建 `.venv` 并安装 `pyproject.toml` / `uv.lock` 中的依赖，同时准备 Python 3.12。

### 2.3 安装 Chromium

```powershell
uv run playwright install chromium
```

只需要在首次部署或升级 Playwright 后执行。若提示缺少系统依赖，按 Playwright 的 Windows 提示处理即可。

### 2.4 配置密钥

```powershell
Copy-Item .env.example .env
notepad .env
```

若 `.env` 已存在，不要直接覆盖，按变量表补齐缺失项即可。`.env` 已被 `.gitignore` 排除，**不要提交**。需要填写 4 个核心账号/应用凭据（登录账号、登录密码、App ID、App Secret），以及验证码和通知所需的 2 个密钥：

| 变量 | 说明 |
| --- | --- |
| `RPA_USERNAME` | 标准查新网站登录账号 |
| `RPA_PASSWORD` | 标准查新网站登录密码 |
| `FEISHU_APP_ID` | 飞书自建应用 App ID |
| `FEISHU_APP_SECRET` | 飞书自建应用 App Secret |
| `DASHSCOPE_API_KEY` | 通义千问 API Key，验证码识别用 |
| `FEISHU_WEBHOOK` | 飞书群机器人 Webhook，运行通知用 |

`app/core/config.py` 对这 6 个变量都做非空校验，缺任意一个都会启动失败并提示 `缺少环境变量 XXX`。

### 2.5 检查业务配置（可选）

`config/settings.yaml` 已包含站点地址、飞书表 ID、目录、浏览器和任务参数。换环境或换表时修改这里，不要把密钥写进 YAML：

```powershell
notepad config\settings.yaml
```

关键字段：`site.login_url`、`site.root_url`、`feishu.app_token`、`feishu.table_demand`、`feishu.table_library`、`feishu.wiki_space_id`、`feishu.wiki_parent_token`、`feishu.wiki_base_url`、`feishu.upload_folder_name`、`paths.downloads`、`paths.logs`、`paths.state_file`、`paths.database`、`browser.headless`、`browser.slow_mo_ms`、`browser.ignore_https_errors`、`task.hostel_days`、`task.download_timeout_s`、`task.record_wait_timeout_s`、`logging.format`、`logging.retention_days`、`artifacts.enabled`、`artifacts.dir`、`artifacts.retention_days`、`artifacts.save_html`、`cleanup.enabled`、`cleanup.retention_days`、`cleanup.remote_temp_folders`。

### 2.6 试跑

先只检索、不下单、不回写需求表（dry-run 下不发送任何飞书消息）：

```powershell
uv run --no-sync python -m app.main daily --dry-run
```

首次排查页面问题建议同时打开浏览器：

```powershell
uv run --no-sync python -m app.main daily --headful --dry-run
```

退出码 `0` 表示本次执行未产生失败项；非 `0` 表示有失败，具体见日志和飞书通知。完整退出码约定（1 失败/待核验、2 参数错误、3 配置错误、4 登录失败、5 锁冲突、130 中断）见 [operations.md](operations.md)。

## 3. 手动运行

推荐用脚本运行，它会统一 UTF-8、切换项目根目录、定位 uv，并把退出码写入 `logs\run_daily.log`：

```powershell
Set-Location F:\work\StandardRPA
.\scripts\run_daily.ps1
.\scripts\run_daily.ps1 -DryRun
.\scripts\run_daily.ps1 -Headful
.\scripts\run_daily.ps1 -Headful -DryRun
```

若执行策略拦截脚本，用：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\run_daily.ps1 -DryRun
```

也可以直接调用 CLI（不会写 `run_daily.log`，但会写 Python 日志）：

```powershell
uv run --no-sync python -m app.main daily
uv run --no-sync python -m app.main daily --headful
uv run --no-sync python -m app.main daily --dry-run
```

新增命令：`search`（单条/批量只读检索）、`monthly`（默认按原月度 RPA 对齐执行托管清单作废替代流程；带 `--file` 时为只读快照比对）、`doctor`（离线自检）、`status`（运行状态查询）、`cleanup`（清理预览/执行）、`backup`/`restore`（数据库备份恢复）。参数见 `python -m app.main --help` 或 [operations.md](operations.md)。月度任务可通过任务计划调用 `scripts/run_daily.ps1 -Command monthly`（建议每月 1 日），首次上线前先执行 `monthly --dry-run` 核对清单与检索结果。

## 4. 注册定时任务

脚本使用 `Register-ScheduledTask` 注册任务 `StandardRPA-Daily`，重复执行会先删除同名任务再注册，可安全重跑。

```powershell
Set-Location F:\work\StandardRPA
.\scripts\register_scheduled_task.ps1
```

指定每天触发时间：

```powershell
.\scripts\register_scheduled_task.ps1 -Time "08:30"
```

执行策略拦截时：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\register_scheduled_task.ps1 -Time "08:30"
```

参数：

| 参数 | 默认值 | 说明 |
| --- | --- | --- |
| `-Time` | `08:30` | 每天触发时间，24 小时制 `HH:mm` |
| `-RunAsUser` | 当前 Windows 用户 | 任务运行账号，交互式登录令牌 |
| `-Highest` | 关闭 | 以最高权限运行；见下方说明 |
| `-Unregister` | 关闭 | 只删除 `StandardRPA-Daily`，不注册 |

若注册时提示拒绝访问，请从“以管理员身份运行”的 PowerShell 重试；这是创建任务的权限问题，不代表一定要加 `-Highest`。

任务设置：

- 每天触发一次。
- 允许电池供电时启动（关闭“仅在使用交流电时运行”）。
- 错过后尽快补跑（`StartWhenAvailable = True`）。
- 不允许多实例，新实例直接忽略（`MultipleInstances = IgnoreNew`）。
- 单次执行超时 2 小时（`ExecutionTimeLimit = 2:00:00`）。
- 动作为 `powershell.exe -NoProfile -ExecutionPolicy Bypass -File "<仓库>\scripts\run_daily.ps1"`。任务锁由执行器统一获取（`daily`/`search`/`monthly`/`cleanup`），重复启动会以退出码 `5` 退出。

任务以 `-RunAsUser` 指定用户（默认当前用户）的**交互式令牌**运行，因此触发时该用户需要已登录。若需要“无论用户是否登录都运行”，要额外提供账号密码或改用服务账号，当前脚本未做这种配置。

**关于 `-Highest`**：只有任务确实需要管理员令牌时才加，例如访问受保护目录、读取由管理员安装的浏览器目录。日常查新通常不需要，默认 `Limited` 即可，避免扩大权限。注册或删除最高权限任务必须从“以管理员身份运行”的 PowerShell 执行。

### 查看与测试

```powershell
Get-ScheduledTask -TaskName "StandardRPA-Daily" | Format-List TaskName, State, TaskPath
Get-ScheduledTaskInfo -TaskName "StandardRPA-Daily" | Format-List TaskName, LastRunTime, LastTaskResult, NextRunTime, NumberOfMissedRuns
Start-ScheduledTask -TaskName "StandardRPA-Daily"
```

`Start-ScheduledTask` 会立即按真实模式跑一次（不带 `--dry-run`），确认试跑无误后再用。查看结果：

```powershell
Get-ScheduledTaskInfo -TaskName "StandardRPA-Daily" | Format-List LastRunTime, LastTaskResult, NextRunTime
```

### 删除任务

```powershell
.\scripts\register_scheduled_task.ps1 -Unregister
```

也可以直接：

```powershell
Unregister-ScheduledTask -TaskName "StandardRPA-Daily" -Confirm:$false
```

## 5. 日志与产物

| 路径 | 内容 |
| --- | --- |
| `logs\YYYYMMDD.log` | Python 业务日志，UTF-8 |
| `logs\run_daily.log` | PowerShell 启动脚本的执行记录，每行含时间戳和退出码 |
| `downloads\` | 下载的 PDF |
| `.cache\state.json` | Playwright 登录状态 |
| `.cache\state.db` | SQLite 运行状态、幂等与断点数据 |
| `.cache\daily.lock` | 进程互斥锁 |
| `logs\artifacts\` | 失败现场截图与脱敏元数据（按 `artifacts.*` 配置） |
| `backups\` | 数据库备份（`backup` 命令 / `scripts\backup_db.ps1`） |

查看最近的日志：

```powershell
Get-Content -Path .\logs\run_daily.log -Tail 20 -Encoding UTF8
Get-Content -Path (Join-Path ".\logs" ((Get-Date).ToString("yyyyMMdd") + ".log")) -Tail 50 -Encoding UTF8
```

`run_daily.log` 每行形如：

```text
2026-11-27 08:30:00 exit=0 mode=default
```

`mode` 为 `default`、`headful`、`dry-run` 或 `headful,dry-run`。

## 6. 常见问题

### 6.1 中文乱码

`run_daily.ps1` 已设置 `[Console]::OutputEncoding` 和 `PYTHONIOENCODING=utf-8`。仍然乱码时：

```powershell
chcp 65001
```

读取日志时显式指定编码：

```powershell
Get-Content .\logs\run_daily.log -Tail 20 -Encoding UTF8
```

不要在 PowerShell 5.1 里用 `>` 重定向日志（默认写 UTF-16），改用 `Out-File -Encoding utf8` 或 `Tee-Object`。

### 6.2 找不到 uv

先确认：

```powershell
Get-Command uv -ErrorAction SilentlyContinue
Test-Path "E:\Tools\uv-env\Scripts\uv.exe"
```

`run_daily.ps1` 会先找 PATH，再回退到上述固定路径。两处都没有时，请安装 uv 或把 uv 所在目录加入 PATH。未找到时 `logs\run_daily.log` 会记录：

```text
exit=1 mode=uv-not-found error=未找到 uv
```

### 6.3 验证码识别失败

现象：日志出现“验证码识别结果不合法”、登录失败，或飞书收到处理失败通知。

排查：

1. 确认 `.env` 的 `DASHSCOPE_API_KEY` 有效、账户有余额。
2. 确认机器可访问 `https://dashscope.aliyuncs.com`。
3. 用 `-Headful` 观察登录页，确认验证码图片正常加载。
4. 查看当天 `logs\YYYYMMDD.log` 中的具体识别结果和 HTTP 错误。

登录页每次尝试都会重新获取验证码，最多 3 次；仍失败会抛 `LoginError` 并中止本次任务。当前流程没有人工输入验证码的交互；密钥、余额和网络正常但持续失败时，先检查日志再重跑。

### 6.4 浏览器残留

正常结束会关闭 Chromium。任务被强杀或进程异常退出时，可能残留 Playwright 自带的 Chromium 进程（`chrome.exe` 或 `headless_shell.exe`）。先只列出 Playwright 的进程，避免误伤个人浏览器：

```powershell
Get-CimInstance Win32_Process |
    Where-Object {
        $_.Name -in @("chrome.exe", "headless_shell.exe") -and
        $_.CommandLine -like "*ms-playwright*"
    } |
    Select-Object ProcessId, Name, CommandLine
```

确认后只结束这些进程：

```powershell
Get-CimInstance Win32_Process |
    Where-Object {
        $_.Name -in @("chrome.exe", "headless_shell.exe") -and
        $_.CommandLine -like "*ms-playwright*"
    } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force }
```

`.cache\daily.lock` 由 filelock 管理，进程退出后锁会自动释放；确认没有 `daily` 在跑之前，不要手工删除或改动锁文件。

### 6.5 计划任务没有执行或执行失败

依次检查：

1. 触发时当前用户是否已登录（任务使用交互式令牌）。
2. `Get-ScheduledTaskInfo` 的 `LastRunTime`、`LastTaskResult`、`NextRunTime`。
3. 手动运行 `.\scripts\run_daily.ps1` 是否正常，排除代码或密钥问题。
4. `logs\run_daily.log` 是否出现 `exit=1`，以及当天 Python 日志的具体错误。
5. 任务动作中的仓库路径是否仍为当前路径（移动过仓库需重新注册）。
6. uv 是否在 PATH 或固定回退位置。

手动触发一次并观察：

```powershell
Start-ScheduledTask -TaskName "StandardRPA-Daily"
Get-ScheduledTaskInfo -TaskName "StandardRPA-Daily" | Format-List LastRunTime, LastTaskResult, NextRunTime
```

### 6.6 提示缺少环境变量

启动时报 `缺少环境变量 RPA_USERNAME` 等，说明 `.env` 不存在或对应项为空。确认 `.env` 位于项目根目录，并填齐 6 个变量；`.env` 不要提交到 Git。

### 6.7 Playwright 提示找不到浏览器

重新安装 Chromium：

```powershell
uv run playwright install chromium
```


## 7. 初始化、升级与备份恢复

- 初始化：`powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\setup.ps1`（执行 `uv sync`、安装 Chromium、按需从 `.env.example` 创建 `.env`（不覆盖已有）、运行 `doctor`）。
- 自检：`uv run --no-sync python -m app.main doctor`（离线，不访问站点/飞书，不输出密钥内容）。
- 备份：`powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\backup_db.ps1` 或 `python -m app.main backup`，默认输出到 `backups\state-时间戳.db` 并校验完整性。
- 升级：拉取代码后执行 `uv sync` 与 `uv run playwright install chromium`；首次运行新版本时 SQLite 会自动迁移，迁移前生成 `.cache\state.db.bak.v<旧版本>`。
- 回滚/恢复：`python -m app.main restore --from <备份文件> --confirm`；会先校验备份完整性并把当前库另存为 `<db>.before-restore`。数据库只保存本地状态，恢复后请先运行 `doctor`、`status`，再以 `daily --dry-run` 观察，正式运行会按幂等与远端核验规则执行，不会盲目重复下单/上传。
- 清理：先 `cleanup --dry-run` 预览，再执行 `cleanup`；远端临时文件夹清理默认关闭，需在 `settings.yaml` 显式开启 `cleanup.remote_temp_folders`。


## 桌面助手、定时调度与 EXE 部署

- 桌面 GUI 使用 PySide6，开发环境先执行 `uv sync --extra gui --extra scheduler --extra build`，再运行 `uv run --no-sync python -m app.gui_main`；详见 [gui.md](gui.md)。
- 新版定时调度使用 Windows Task Scheduler 原生任务（`StandardRPA-Schedule-Daily/Monthly`），在 GUI 中开启并保存；计划默认关闭，运行条件与实机验证清单见 [scheduler.md](scheduler.md)。
- EXE 构建与分发：`scripts/build_exe.ps1` → `scripts/init_install.ps1`，同一 `StandardRPA.exe` 双击启动 GUI、带参数执行 CLI；程序目录与 `%LOCALAPPDATA%\StandardRPA` 数据目录分离，升级不覆盖配置/数据，详见 [packaging.md](packaging.md)。
- Windows 专属能力（pywin32 COM、开机启动、任务计划）按平台通过可选依赖提供；`schedule`/`run-schedule` 在非 Windows 环境返回明确错误。
