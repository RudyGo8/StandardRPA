# StandardRPA 标准查新助手

轻量级 Windows 标准查新自动化工具：从飞书多维表格读取需求，自动登录标准网站完成检索、下单、PDF 下载、飞书知识库归档与多维表格回写，并发送飞书结果卡片。支持日常查新、月度查新、桌面 GUI、Windows 定时调度和可选 AI 辅助元素定位。

## 一、使用打包版

### 1. 安装初始化

把打包目录 `StandardRPA`（包含 `StandardRPA.exe` 和 `_internal`）复制到本机，例如 `D:\StandardRPA`，并确保其中/旁边有 `init_install.ps1`。

在 `init_install.ps1` 所在目录打开 cmd 执行：

```cmd
powershell -NoProfile -ExecutionPolicy Bypass -File .\init_install.ps1 -SourceDir "." -CreateDesktopShortcut
```

脚本会安装程序到 `%LOCALAPPDATA%\Programs\StandardRPA`，创建数据目录 `%LOCALAPPDATA%\StandardRPA`，安装 Chromium 并做启动自检。

### 2. 填写密钥

编辑独立数据目录中的 `.env`（该文件在资源管理器中可能看不见，直接用记事本打开）：

```cmd
notepad "%LOCALAPPDATA%\StandardRPA\.env"
```

可从旧电脑正常运行的 `.env` 直接复制全部内容覆盖，或填写：

```dotenv
RPA_USERNAME=标准网站账号
RPA_PASSWORD=标准网站密码
FEISHU_APP_ID=飞书应用 App ID
FEISHU_APP_SECRET=飞书应用 App Secret
DASHSCOPE_API_KEY=验证码识别 API Key
FEISHU_WEBHOOK=飞书群机器人 Webhook
```

启用 AI 辅助定位时，另设环境变量 `STANDARD_RPA_AI_API_KEY`。真实密钥不要提交到 Git 或发到公开群。

### 3. 自检与启动

```cmd
"%LOCALAPPDATA%\Programs\StandardRPA\StandardRPA.exe" browser-check
"%LOCALAPPDATA%\Programs\StandardRPA\StandardRPA.exe" doctor
```

然后双击桌面 `StandardRPA` 快捷方式：

- 点击卡片上的「参数配置」设置范围、最大数量、无头、模拟运行、飞书通知；建议先勾选「模拟运行」试跑。
- 点击「立即执行」运行一次；点击「停止任务」可协作式停止。
- 打开卡片右上角「定时执行」并选择周期/时间，即保存配置并注册 Windows 计划任务；「立即执行」才是马上运行。
- 云电脑请保持 Windows 用户已登录、不休眠、不自动关机，时区设为北京时间。

## 二、数据保存位置

- 程序目录：`%LOCALAPPDATA%\Programs\StandardRPA`
- 数据根目录：`%LOCALAPPDATA%\StandardRPA`（可用 `STANDARD_RPA_HOME` 覆盖）

| 内容 | 相对数据根目录 |
| --- | --- |
| 标准 PDF | `downloads\` |
| 月度托管清单表格 | `downloads\monthly\` |
| 运行日志 | `logs\YYYYMMDD.log` |
| 失败现场截图 | `logs\artifacts\` |
| SQLite 状态库 | `.cache\state.db` |
| 浏览器登录态 | `.cache\state.json` |
| 备份 | `backups\` |
| 业务配置 | `config\settings.yaml` |
| 密钥 | `.env` |

开发环境的数据根目录为仓库根目录，相对路径相同。

## 三、如何更新

1. 关闭正在运行的 `StandardRPA` 窗口，确认没有任务在执行。
2. 用新版本完整覆盖程序目录 `StandardRPA`（包含 `_internal` 和 `StandardRPA.exe`）。
3. 在该目录执行（Chromium 已安装，可跳过浏览器下载）：

```cmd
powershell -NoProfile -ExecutionPolicy Bypass -File .\init_install.ps1 -SourceDir "." -SkipBrowser
```

4. 数据目录 `%LOCALAPPDATA%\StandardRPA` 下的 `.env`、`settings.yaml`、`state.db`、日志和下载会保留，不会被覆盖。
5. 如果安装路径发生变化，打开 GUI「系统设置 → 修复调度」，或执行：

```cmd
"%LOCALAPPDATA%\Programs\StandardRPA\StandardRPA.exe" schedule --repair
"%LOCALAPPDATA%\Programs\StandardRPA\StandardRPA.exe" browser-check
```

6. 如数据库需要升级，首次启动自动迁移，迁移前在 `.cache` 下保留旧版本备份。

## 四、开发与构建

```powershell
uv sync --extra gui --extra scheduler --extra build
uv run --no-sync python -m app.gui_main              # 开发模式启动 GUI
uv run --no-sync python -m app.main --help           # CLI 帮助
uv run --no-sync python -m app.main daily --dry-run  # 模拟运行
uv run --no-sync python -m pytest -q                 # 自动化测试
.\scripts\build_exe.ps1                              # 构建 EXE
```

更多文档：

- [桌面 GUI](docs/gui.md)
- [定时调度](docs/scheduler.md)
- [AI 辅助元素定位](docs/ai-locator.md)
- [EXE 打包、升级、卸载](docs/packaging.md)
- [部署与运维](docs/deployment.md) · [运维排查](docs/operations.md) · [业务规则](docs/business-rules.md)
