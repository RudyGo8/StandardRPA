# AGENTS.md

给后续 AI/开发者看的项目约定。先读本文件，再改代码。

## 项目目标

标准查新自动化：从飞书多维表格读取需求，用 Playwright 登录标准网站，检索、下单、下载 PDF，回写飞书；同时提供只读检索、月度查新、环境自检、状态查询、清理与备份等轻量运维能力。替代原有八爪鱼 RPA，按需启动、跑完退出。

## 硬约束

- **不引入 Web 框架、外部数据库服务、常驻进程、消息队列、监听端口。** 入口是 `python -m app.main <task>`（桌面端 `python -m app.gui_main` / 打包后 `StandardRPA.exe`），由 Windows 任务计划或手动触发；本地状态只使用标准库 SQLite（`sqlite3`，默认 `.cache/state.db`，或打包后的 `%LOCALAPPDATA%\StandardRPA\.cache\state.db`）。
- **CLI/核心业务不得强制依赖 GUI**：PySide6、pywin32、PyInstaller 是可选依赖（`gui` / `scheduler` 仅 Windows marker / `build`）；核心模块不得在顶层导入 PySide6。
- **不硬编码账号、密码、App Secret、API Key、Webhook。** 密钥只放 `.env`，业务配置只放 `config/settings.yaml`。
- **不改飞书多维表格结构。** 表 ID、字段名（“提交时间”“是否完成”“标准链接”“标准编号”“标准名称”）是外部契约；确需变更先问用户。
- **不提交 `.env`、`logs/`、`downloads/`、`.cache/`、`backups/`、`docs/rpa-source/`。**
- **不新增无必要的 utils / manager / service 层。** 横切基础放 `app/core/`，运行时放 `app/runtime/`，运维命令放 `app/commands/`，外部适配放 `app/adapters/`，业务模块放 `app/modules/<业务>/`，测试放根目录 `tests/`。
- **不重复实现已有能力。** 改前先搜 `core/`、`runtime/`、`adapters/`、`modules/`；登录、浏览器、飞书、下载、验证码、日志、状态、清理都复用现有封装。

## 目录职责

| 路径 | 职责 |
| --- | --- |
| `app/main.py` / `app/entry.py` / `app/gui_main.py` | CLI 入口与打包统一入口（无参数 GUI，有参数 CLI）；纯 CLI 不加载 PySide6 |
| `app/core/config.py` | `.env` + `settings.yaml` 延迟加载、缓存与校验（`get_settings`） |
| `app/core/logger.py` | 控制台 + `logs/YYYYMMDD.log`，文本/JSON、结构化上下文与保留期清理 |
| `app/core/lock.py` | filelock 进程互斥，冲突抛 `LockError` |
| `app/core/errors.py` | `AppError` / `BusinessError` / `LoginError` / `OutcomeUnknownError` |
| `app/core/context.py` | `TaskContext` / `ItemResult` / `TaskResult`（含 `needs_review` 统计） |
| `app/core/database.py` | SQLite 连接、`PRAGMA user_version` 迁移、迁移前备份、备份/恢复 |
| `app/core/exit_codes.py` | 统一退出码常量 |
| `app/runtime/registry.py` | 显式任务注册表（daily/search/monthly/run-schedule/schedule/install-browser/doctor/status/cleanup/backup/restore）与任务 GUI 元数据 |
| `app/runtime/executor.py` | 统一加锁、计时、日志上下文、异常→退出码、任务摘要、拿到锁后清理取消标记 |
| `app/runtime/parameters.py` | 统一参数定义/校验/条件显示/相对日期/脱敏快照，CLI、GUI、调度共享 |
| `app/runtime/settings_store.py` | SQLite 系统设置与任务保存参数持久化、优先级解析、配置覆盖辅助 |
| `app/scheduler/` | `models.py` 纯时间计算（每天/工作日/每周/每月/月末/闰年）、`service.py` 计划配置/实例去重/排队/一致性修复、`windows.py` pywin32 COM 适配 |
| `app/gui/` | PySide6 主窗口、卡片、弹窗、QProcess 进程管理、主题 QSS/令牌/SVG 资源（只能由 GUI 入口导入） |
| `app/commands/` | doctor / status / cleanup / backup(+restore) / schedule / browser_install 运维命令 |
| `app/adapters/browser/` | `BrowserSession`、`wait_frame`、原子安全下载、异常现场采集、`healing.py` 公共分级定位（L1-L6 确定性校验/历史/AI 候选） |
| `app/adapters/feishu/` | 认证、HTTP（`RequestMode` 分类重试）、多维表格、知识库分步上传/核验、消息通知 |
| `app/adapters/llm/` | OpenAI 兼容 Chat Completions 客户端（仅元素候选 JSON 匹配，密钥只读环境变量） |
| `app/adapters/captcha.py` | 验证码识别（分类重试） |
| `app/modules/standard/models.py` | 需求、标准信息、检索/归档/通知结果、月度变化等模型 |
| `app/modules/standard/rules.py` | 规范化/精确匹配/版本与文件身份/需求指纹/检索解析/月度比对/PDF 校验 |
| `app/modules/standard/pages/` | 登录、检索、购物车、索取记录、托管标准管理页面对象（只做交互与提取） |
| `app/modules/standard/services/` | 需求、登录、检索、下单、下载、归档、回写、通知、状态仓库、清理、托管导出 Excel 解析 |
| `app/modules/standard/workflows/` | `daily.py` / `search.py` / `monthly_live.py`（原月度 RPA 对齐流程）/ `monthly.py`（月度 CLI 与只读快照比对）/ `common.py`（共享阶段、归档、清理） |
| `tests/` | 自动化测试；`tests/fixtures/site/` 为本地静态测试页面 |
| `packaging/StandardRPA.spec` | PyInstaller onedir 配置：同 EXE 双击 GUI / 带参数 CLI；不打包 `.env`/登录态/日志/数据库 |
| `docs/` | 含 `gui.md` / `scheduler.md` / `ai-locator.md` / `packaging.md` 等使用与部署说明 |

## 代码风格与可靠性约束

- 注释、docstring 用中文；公开函数写清楚输入、输出和副作用。
- 使用 **同步 Playwright API**，不要引入 async 版本；页面定位禁止凭空猜 XPath/CSS。
- 页面结构/业务校验错误抛 `BusinessError`；登录重试后仍失败抛 `LoginError`；非幂等写请求结果未知抛 `OutcomeUnknownError`。不要用裸 `Exception` 表达业务语义。
- 单条标准失败不能中断整批；单条异常隔离并记录状态/日志/告警。
- **副作用操作禁止盲目重试**：下单、上传、移动、新增记录、发送通知必须先落盘阶段；结果未知时先核验远端唯一标识，无法确认转 `needs_review` / `notify_state=unknown`，不自动重复执行。
- **HTTP 重试分类**：只读/幂等请求用 `RequestMode.SAFE`；非幂等写用 `RequestMode.NON_IDEMPOTENT`。`tenacity` 仅对网络/429/限流码/可重试 5xx；业务错误不重试。
- 业务完成状态 `business_done` 与通知状态 `notified/notify_state` 独立；通知/清理失败不得改变业务结果。
- 幂等键：需求级 `record_id` + 业务字段指纹（排除机器人/系统字段）；文件级 `规范化标准编号|年份版本`。
- 配置通过 `get_settings()` 延迟加载；`python -m app.main --help` 不得依赖 `.env`；默认开启 HTTPS 证书校验。
- 统一 `get_logger(__name__)`，不要 `print` 日志（CLI 命令输出用 `sys.stdout.write`）；日志/异常不得包含密码、token、Cookie、Webhook URL；异常现场跳过登录页并脱敏 URL。
- 清理只处理归属明确且已归档/已确认空的内容；远端临时文件夹清理默认关闭。
- 浏览器通过 `BrowserSession` 获取，不要临时 `sync_playwright()` 启动新浏览器。
- GUI 任务必须通过 `QProcess` 独立子进程/CLI 执行，禁止在 GUI 主线程运行 Playwright、飞书、大模型请求或阻塞等待；页面元素定位优先复用 `healing.py`，AI 只能返回候选 ID，不得执行 AI 生成的代码/JS，不得自动替换高风险操作（下单/删除/覆盖/审批）。
- 调度配置与计划实例保存在 SQLite；Windows 计划任务只持有稳定程序路径与 `run-schedule --id <daily|monthly>`，注册失败必须反馈真实原因且不得写入虚假启用状态。
- 保持 Python 3.12 类型写法与 `from __future__ import annotations`；依赖用 uv 管理，不要手工改 `.venv`。

## 验证要求

- 改完执行：
  ```powershell
  uv sync --extra gui --extra scheduler --extra build
  uv run --no-sync ruff format .
  uv run --no-sync ruff check .
  uv run --no-sync ruff format --check .
  uv run --no-sync python -m compileall -q app tests
  uv run --no-sync python -m pytest -q
  ```
- 页面选择器必须用 `--headful`、`scripts/probe_*.py` 或 `tests/fixtures/site/` 本地页面验证。
- 修改 PowerShell 脚本后做解析检查（`.ps1` 必须 UTF-8 with BOM）：
  ```powershell
  $errs = $null
  $null = [System.Management.Automation.Language.Parser]::ParseFile((Resolve-Path ".\scripts\run_daily.ps1").Path, [ref]$null, [ref]$errs)
  $errs
  ```
  对 `scripts/` 下所有 `.ps1` 同样执行。
- 自动化测试不得访问真实站点/飞书/生产凭证，不得真实下单、上传、回写、通知（`RUN_LIVE=1` 的真实冒烟需显式授权）。
- 至少跑一次 `daily --dry-run` 的时机仅在用户明确允许访问真实环境时；本地验证优先使用 Mock 与测试。
- 不执行 git push、强制重置或覆盖用户修改；提交前检查 `git diff`，确认无调试代码、临时探针、密钥与无关改动。

## 常用命令

```powershell
# 安装与自检
uv sync
uv run playwright install chromium
uv run --no-sync python -m app.main --help
uv run --no-sync python -m app.main doctor

# 业务与只读命令
uv run --no-sync python -m app.gui_main
uv run --no-sync python -m app.main daily [--date-mode ...] [--limit N] [--dry-run] [--headful] [--no-notify]
uv run --no-sync python -m app.main run-schedule --id daily
uv run --no-sync python -m app.main schedule [--repair] [--json]
uv run --no-sync python -m app.main install-browser
uv run --no-sync python -m app.main search "GB/T 19994-2026" [--json]
uv run --no-sync python -m app.main monthly [--dry-run] [--headful]
uv run --no-sync python -m app.main monthly --file standards.txt [--snapshot snap.json]
uv run --no-sync python -m app.main status [--failed] [--run-id N] [--json]
uv run --no-sync python -m app.main cleanup [--dry-run]
uv run --no-sync python -m app.main backup [--output path]
uv run --no-sync python -m app.main restore --from path --confirm

# 检查与基准
uv run --no-sync ruff check .
uv run --no-sync python -m app.main --help
uv run --no-sync python -m pytest -q --cov=app --cov-report=term
uv run --no-sync python scripts/benchmark.py

# 部署脚本
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\run_daily.ps1 -DryRun
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\run_daily.ps1 -Command doctor
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\register_scheduled_task.ps1 -Time "08:30"
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\build_exe.ps1
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\init_install.ps1
```

退出码：`0` 成功/无需求；`1` 失败/待核验/运行异常；`2` 参数/子命令错误；`3` 配置错误；`4` 登录失败；`5` 任务锁冲突；`130` 人工中断。
