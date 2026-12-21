# AGENTS.md

给后续 AI/开发者看的项目约定。先读本文件，再改代码。

## 项目目标

标准查新自动化：从飞书多维表格读取需求，用 Playwright 登录标准网站，检索、下单、下载 PDF，最后回写飞书。替代原有八爪鱼 RPA，按需启动、跑完退出。

## 硬约束

- **不引入 Web 框架、外部数据库服务、常驻进程、消息队列、监听端口。** 入口只有 `python -m app.main daily`，由 Windows 任务计划触发；本地状态仅使用标准库 SQLite（`sqlite3`，默认 `.cache/state.db`）。
- **不硬编码账号、密码、App Secret、API Key、Webhook。** 密钥只放 `.env`，业务配置只放 `config/settings.yaml`。
- **不改飞书多维表格结构。** 表 ID、字段名（如“提交时间”“是否完成”“标准链接”“标准编号”“标准名称”）是外部契约，只读写已有字段；确需变更先问用户。
- **不提交 `.env`、`logs/`、`downloads/`、`.cache/`。**
- **不新增无必要的 utils / manager / service 层。** 横切基础放 `app/core/`，外部系统适配放 `app/adapters/`，业务模块放 `app/modules/<业务>/`（`pages` / `services` / `workflows` / `models.py` / `rules.py`），测试统一放根目录 `tests/`。
- **不重复实现已有能力。** 改前先搜 `adapters/`、`modules/`、`core/`；登录、浏览器、飞书、下载、验证码都应复用现有封装。

## 目录职责

| 路径 | 职责 |
| --- | --- |
| `app/main.py` | CLI 参数解析与子命令分发 |
| `app/core/config.py` | 读取 `.env` + `settings.yaml`，提供 `settings` 单例 |
| `app/core/logger.py` | 控制台 + `logs/YYYYMMDD.log`，统一 UTF-8 |
| `app/core/lock.py` | filelock 进程互斥，同一时间只允许一个 daily |
| `app/core/errors.py` | `AppError` / `BusinessError` / `LoginError` |
| `app/core/context.py` | `TaskContext` / `ItemResult` / `TaskResult`（业务状态与通知状态分离） |
| `app/core/database.py` | SQLite 连接与 `PRAGMA user_version` 版本化迁移 |
| `app/adapters/browser/` | `BrowserSession`、`wait_frame`、下载落盘（不含业务页面逻辑） |
| `app/adapters/feishu/` | 认证、HTTP、多维表格、知识库、消息通知（通用 API，不含国标字段映射） |
| `app/adapters/captcha.py` | 验证码识别 |
| `app/modules/standard/models.py` | 需求、标准信息、检索/加购判定等模型 |
| `app/modules/standard/rules.py` | 业务规则（纯函数，便于测试） |
| `app/modules/standard/pages/` | 登录、检索、购物车、详情页的定位与操作（只做交互和数据提取） |
| `app/modules/standard/services/` | 需求拉取、登录、检索、下单、下载、归档、回写、通知、飞书字段映射、状态仓库（state.py）、清理（cleanup.py） |
| `app/modules/standard/workflows/daily.py` | daily 流程编排、断点续跑、幂等控制、单条失败隔离与顶层异常处理 |
| `tests/` | 自动化测试；`tests/fixtures/site/` 为本地静态测试页面 |

## 代码风格

- 注释、docstring 用中文；公开函数写清楚输入、输出和副作用。
- 使用 **同步 Playwright API**（`playwright.sync_api`），不要引入 async 版本。
- 页面结构不符、数据不合法、接口返回异常等业务问题抛 `BusinessError`；登录重试后仍失败抛 `LoginError`。不要用裸 `Exception` 表达业务语义。
- 单条标准失败不能中断整批；记录日志、发飞书告警，继续处理下一条。通知发送失败不能改变已完成业务状态。
- 统一用 `get_logger(__name__)`，不要在 `app/` 里用 `print`。日志和异常信息不得包含密码、token、Webhook URL。
- 网络调用用 `httpx`；仅对网络异常、429/限流码与可重试 5xx 用 `tenacity` 重试，业务错误不要重试。
- 下单、上传等有副作用的操作禁止盲目重试；重试前必须先核验远端执行结果（索取记录 / 知识库同名节点）。
- 业务完成状态（`business_done`）与通知状态（`notified`）相互独立；通知/清理失败不得改变业务结果。
- 配置通过 `get_settings()` 延迟加载，`python -m app.main --help` 不得依赖 `.env`。
- 浏览器一律通过 `BrowserSession` 获取，不要在任务代码里临时 `sync_playwright()` 启动新浏览器。
- 保持 Python 3.12 类型写法；遵循现有文件的 `from __future__ import annotations`。
- 依赖用 uv 管理，新增依赖前先确认标准库/现有依赖不能完成；不要手工改 `.venv`。

## 验证要求

- **页面定位必须用真实浏览器验证，禁止凭空猜 XPath/CSS。** 用 `--headful`、`scripts/probe_*.py` 或 `tests/fixtures/site/` 本地页面确认 selector 唯一且可点击/可读，再写进 `app/modules/standard/pages/`。
- 改完先做静态检查与格式化：
  ```powershell
  uv run --no-sync ruff format .
  uv run --no-sync ruff check .
  uv run --no-sync ruff format --check .
  ```
- 语法/导入检查：
  ```powershell
  uv run --no-sync python -m compileall -q app
  ```
- 跑自动化测试（使用 Mock、本地页面与临时/内存 SQLite，不会真实下单/上传/回写/通知）：
  ```powershell
  uv run --no-sync python -m pytest -q
  ```
- 至少跑一次 dry-run，确认检索链路：
  ```powershell
  uv run --no-sync python -m app.main daily --dry-run
  ```
- 涉及页面操作时再用有头模式验证：
  ```powershell
  uv run --no-sync python -m app.main daily --headful --dry-run
  ```
- PowerShell 脚本改完做解析检查：
  ```powershell
  $errs = $null
  $null = [System.Management.Automation.Language.Parser]::ParseFile((Resolve-Path ".\scripts\run_daily.ps1").Path, [ref]$null, [ref]$errs)
  $errs
  ```
  对 `register_scheduled_task.ps1` 同样执行一次；`.ps1` 需保存为 **UTF-8 with BOM**，否则 Windows PowerShell 5.1 会把中文注释解析乱。
- **不要为了验证真实下单、真实回写或注册生产计划任务。** 用 `--dry-run`；计划任务相关改动只做语法检查或在用户明确要求时再注册。
- 提交前检查 `git diff`，确认没有调试代码、临时探针、密钥和无关改动。

## 常用命令

```powershell
# 安装依赖 / 浏览器
uv sync
uv run playwright install chromium

# 本地运行
uv run --no-sync python -m app.main daily
uv run --no-sync python -m app.main daily --headful
uv run --no-sync python -m app.main daily --dry-run
uv run --no-sync python -m app.main daily --headful --dry-run

# 检查
uv run --no-sync ruff check .
uv run --no-sync ruff format --check .
uv run --no-sync python -m compileall -q app
uv run --no-sync python -m pytest -q

# 通过部署脚本运行（带 UTF-8 与 run_daily.log）
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\run_daily.ps1 -DryRun

# 注册/删除计划任务（仅用户明确要求时）
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\register_scheduled_task.ps1 -Time "08:30"
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\register_scheduled_task.ps1 -Unregister
```

退出码约定：`0` 全部成功或无待处理需求；`1` 存在失败项或运行异常；`2` 子命令未实现。
