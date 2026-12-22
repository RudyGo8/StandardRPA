# StandardRPA 标准查新自动化

轻量级外部标准查新与 RPA 执行工具，替代原有八爪鱼 RPA：支持日常查新（飞书需求表监控触发）与月度查新（托管标准 Excel 作废替代处理），登录标准网站完成检索、下单、下载 PDF，归档到飞书知识库并回写多维表格。按需启动，执行完立即退出；单机运行，无 Web 服务/外部数据库/常驻进程。

## 技术栈

- Python 3.12 + [uv](https://docs.astral.sh/uv/)
- Playwright（同步 API，Chromium）
- httpx / tenacity / filelock / PyYAML / python-dotenv
- SQLite（标准库 `sqlite3`，本地运行状态、幂等、断点与备份）
- Ruff / Pytest / pytest-cov / GitHub Actions
- Windows 10/11 + PowerShell 5.1 + 任务计划程序

## 目录结构

```text
app/
├─ main.py                          # CLI 入口（按需加载运行时）
├─ core/                            # 配置、日志、异常、锁、上下文、SQLite、退出码
├─ runtime/                         # 显式任务注册表与统一执行器
├─ commands/                        # doctor / status / cleanup / backup / restore
├─ adapters/
│  ├─ browser/                      # BrowserSession、frame 等待、下载落盘、异常现场
│  ├─ feishu/                       # 认证、HTTP（分类重试）、多维表格、知识库、消息与卡片
│  └─ captcha.py                    # 验证码识别
└─ modules/standard/                # 标准查新业务模块
   ├─ models.py                     # 需求、标准信息、检索/归档/月度结果模型
   ├─ rules.py                      # 规范化、精确匹配、指纹、检索解析、月度比对、校验
   ├─ pages/                        # 登录、检索、购物车、索取记录、托管标准管理页面对象
   ├─ services/                     # 需求、登录、检索、下单、下载、归档、回写、通知、状态、清理、托管 Excel 解析
   └─ workflows/                    # daily / search / monthly（含 common 共享归档/清理）
tests/                              # 自动化测试（Mock + 本地静态页面 + 临时 SQLite）
└─ fixtures/site/                   # 本地静态测试页面
config/settings.yaml                # 业务配置（URL、表格、路径、日志、现场、清理）
.env / .env.example                 # 密钥（.env 已被 gitignore）
scripts/                            # 启动、初始化、备份、计划任务、基准脚本
docs/                               # 部署、架构、业务规则、运维、扩展、性能、重构基线
```

文档索引：[架构](docs/architecture.md) · [业务规则](docs/business-rules.md) · [部署](docs/deployment.md) · [运维](docs/operations.md) · [扩展](docs/extension.md) · [性能](docs/performance.md) · [通知卡片示例](docs/notification-cards.md) · [重构基线](docs/refactor-baseline.md)

## 快速开始

首次部署、密钥填写和计划任务详见 [docs/deployment.md](docs/deployment.md)。先复制 `.env.example` 为 `.env` 并填写密钥；业务参数在 `config/settings.yaml`。

```powershell
uv sync
uv run playwright install chromium
uv run --no-sync python -m app.main doctor
uv run --no-sync python -m app.main daily --dry-run
```

`python -m app.main --help` 不依赖 `.env`，可在配置前查看全部任务与参数。

## CLI 用法

| 子命令 | 说明 |
| --- | --- |
| `daily` | 日常查新：拉取需求 → 登录 → 检索 → 下单 → 下载 → 归档 → 回写；`--headful` / `--dry-run` |
| `search` | 单条/批量只读检索：`<标准编号>` 或 `--file 文件`，可选 `--json` / `--headful`；不下单、不下载、不上传、不回写、不通知 |
| `monthly` | 月度查新（默认按原月度 RPA V1.3 对齐）：导出托管标准 Excel → 筛选作废 → 代替标准检索 → 下单/下载 → 知识库归档 → 回写检索表 → 删除旧托管记录 → 群通知；`--headful` / `--dry-run`。带 `--file` 时走只读清单快照比对（可选 `--snapshot` / `--output` / `--json`） |
| `doctor` | 离线环境自检（Python/依赖/环境变量名/Chromium/目录/SQLite/磁盘/锁）；`--json` |
| `status` | 只读查询运行状态：`--run-id N` / `--failed` / `--limit N` / `--json` |
| `cleanup` | 清理已归档文件与临时文件夹：`--dry-run` 预览 / `--json`；远端默认关闭 |
| `backup` | SQLite 在线备份并校验完整性；`--output 路径` |
| `restore` | 从备份恢复（校验完整性、原库另存）；必须 `--from 路径 --confirm` |

```powershell
uv run --no-sync python -m app.main daily
uv run --no-sync python -m app.main daily --dry-run
uv run --no-sync python -m app.main search "GB/T 19994-2026" --json
uv run --no-sync python -m app.main monthly --dry-run
uv run --no-sync python -m app.main status --failed
```

退出码：`0` 成功/无需求；`1` 存在失败/待核验项或运行异常；`2` 参数错误；`3` 配置错误；`4` 登录失败；`5` 任务锁冲突；`130` 人工中断。PowerShell/计划任务按 0 / 非 0 判定。

## 配置

### config/settings.yaml

| 字段 | 说明 |
| --- | --- |
| `site.login_url` / `site.root_url` | 登录页与登录后后台入口 |
| `feishu.app_token` / `table_demand` / `table_library` | 多维表格与两张表 ID |
| `feishu.wiki_space_id` / `wiki_parent_token` / `wiki_base_url` | 知识库归档目标 |
| `feishu.upload_folder_name` | 云盘临时上传文件夹名称（每次上传新建） |
| `feishu.table_demand_url` / `table_library_url` | 可选：通知卡片「查看需求表 / 查看标准检索表」按钮地址；留空则隐藏对应按钮 |
| `paths.downloads` / `monthly_exports` / `logs` / `state_file` | PDF 下载、月度托管导出 Excel、日志、Playwright 登录态路径 |
| `paths.database` | SQLite 状态数据库，默认 `.cache/state.db` |
| `browser.headless` / `slow_mo_ms` | 浏览器模式与慢动作调试 |
| `browser.ignore_https_errors` | 默认 `false`（开启 HTTPS 证书校验），仅证书异常站点显式开启 |
| `task.hostel_days` / `download_timeout_s` / `record_wait_timeout_s` | 托管天数与等待超时 |
| `monthly.cleanup_retention_days` / `excel_download_timeout_s` / `record_wait_timeout_s` / `download_timeout_s` | 月度清理保留天数（31）与导出/索取记录/下载超时 |
| `logging.format` | `text`（默认）或 `json` |
| `logging.retention_days` | `logs/YYYYMMDD.log` 保留天数，默认 30 |
| `artifacts.enabled` / `dir` / `retention_days` / `save_html` | 失败现场截图与脱敏元数据（登录页不采集） |
| `cleanup.enabled` / `retention_days` | 清理开关与保留天数（默认 7） |
| `cleanup.remote_temp_folders` | 飞书临时文件夹清理，默认 `false`；开启后仅删记录在案且确认为空的文件夹 |

### .env

| 变量 | 说明 |
| --- | --- |
| `RPA_USERNAME` / `RPA_PASSWORD` | 标准网站登录账号密码 |
| `FEISHU_APP_ID` / `FEISHU_APP_SECRET` | 飞书应用凭据 |
| `DASHSCOPE_API_KEY` | 通义千问 API Key（验证码识别） |
| `FEISHU_WEBHOOK` | 飞书群机器人 Webhook |

密钥只从 `.env` 读取，不要写进 `settings.yaml` 或代码；配置延迟加载，缺失时启动报错并返回配置错误码。

## 可靠性设计

- **单机单实例**：filelock 保证同一任务互斥；不引入分布式锁。
- **双层幂等**：需求级（record_id + 业务字段指纹）+ 文件级（规范化标准编号|年份版本）；同一 record_id 业务字段变化会重新处理。
- **断点续跑**：SQLite 保存运行、需求条目、事件、文件归档、断点；未完成运行下次复用续跑。
- **副作用保护**：下单/上传/移动/新增记录/通知禁止盲目重试；HTTP 按 `SAFE` / `NON_IDEMPOTENT` 分类；结果未知转入待人工核验或 `notify_state=unknown`。
- **远端核验**：下单核验索取记录；归档按知识库节点/任务/文件/临时文件夹 token 与文件名逐级核验。
- **通知与业务独立**：飞书群通知统一为 Interactive Card 2.0（标题栏状态色、字段布局、时间、可选跳转按钮）；同一轮执行的多条成功结果合并为一张成功卡片，失败/待人工处理仍逐条通知；通知失败不改变成功状态，失败可补发并恢复原始标准信息、知识库链接与业务时间；未知不自动重发。示例与预览方法见 [docs/notification-cards.md](docs/notification-cards.md)。
- **dry-run**：不建库、不写状态、不产生现场文件，不下单/下载/上传/回写，不实际发送通知。
- **安全**：默认开启 HTTPS 证书校验；日志与异常信息不含密码/token/Webhook；现场采集跳过登录页面并脱敏 URL。

## 日志与产物

- Python 日志：`logs\YYYYMMDD.log`（结构化字段可 JSON）；启动脚本日志：`logs\run_daily.log`
- 失败现场：`logs\artifacts\YYYYMMDD\`
- PDF：`downloads\`；月度托管导出 Excel：`downloads\monthly\`
- 登录态/锁：`.cache\state.json`、`.cache\daily.lock`
- 状态数据库：`.cache\state.db`；默认备份：`backups\`

## 测试与代码检查

测试使用 Mock、本地静态页面与临时/内存 SQLite 隔离外部依赖，**不会**访问真实站点/飞书，也不会真实下单、上传、回写或通知；真实站点冒烟需设置 `RUN_LIVE=1`。

```powershell
uv run --no-sync ruff check .
uv run --no-sync ruff format --check .
uv run --no-sync python -m compileall -q app tests
uv run --no-sync python -m pytest -q
uv run --no-sync python -m pytest -q --cov=app --cov-report=term
```

GitHub Actions 在 Ubuntu 与 Windows 上执行锁文件检查、Ruff、编译检查、PowerShell 语法检查（Windows）与 pytest 覆盖率。

## 部署脚本

| 文件 | 用途 |
| --- | --- |
| `scripts/_common.ps1` | 公共 uv 定位函数 |
| `scripts/setup.ps1` | `uv sync`、安装 Chromium、按需创建 `.env`（不覆盖）、运行 `doctor` |
| `scripts/run_daily.ps1` | 运行任务（默认 daily，可 `-Command search/monthly/doctor/status/cleanup/backup`），记录 `run_daily.log` |
| `scripts/backup_db.ps1` | 调用 `backup` 备份数据库 |
| `scripts/register_scheduled_task.ps1` | 注册/删除 `StandardRPA-Daily` 计划任务 |
| `scripts/benchmark.py` | 本地 Mock/静态页面基准测量 |

```powershell
.\scripts\setup.ps1
.\scripts\run_daily.ps1 -DryRun
.\scripts\backup_db.ps1
.\scripts\register_scheduled_task.ps1 -Time "08:30"
```
