# 架构说明

StandardRPA 是轻量级模块化单体：单机运行、按需启动、执行完即退出；不引入 Web 框架、外部数据库服务、常驻进程或消息队列。本地状态使用标准库 `sqlite3`。

## 分层与依赖方向

```text
app/main.py                              CLI 入口（解析参数后按需加载运行时）
   │
   └─► app/runtime                        通用任务运行时
          ├─ registry.py                  显式任务注册表（11 个任务 + GUI 元数据）
          ├─ parameters.py / settings_store.py  统一参数与 SQLite 配置
          └─ executor.py                  统一加锁、计时、日志上下文、异常→退出码、摘要
                 │
                 └─► app/modules/standard/workflows   业务流程编排
                        │
                        ├─► services               业务能力
                        │     ├─► pages            站点页面交互与数据提取
                        │     ├─► rules            业务规则（纯函数）
                        │     ├─► models           领域模型
                        │     └─► adapters/*       外部系统适配
                        │
                        └─► core                   配置、日志、异常、锁、上下文、SQLite、退出码
   └─► app/commands                      运维命令（doctor/status/cleanup/backup/restore）
```

依赖规则：

- `core` 不依赖业务模块。
- `runtime` 只依赖 `core`，不感知国标编号、页面、飞书字段。
- `adapters` 只依赖 `core`，不包含国标业务判断。
- `pages` 只做站点交互与页面数据提取；业务判定集中在 `rules.py`。
- `rules` 为纯函数（编号规范化、精确匹配、文件身份、指纹、检索/月度比对等）。
- `services` 组合 `pages` / `rules` / `adapters` / 状态仓库。
- `workflows` 只做流程编排与状态机流转。
- `commands` 提供只读或运维入口，不绕过业务服务。

## 目录结构

```text
app/
├─ main.py
├─ core/            config / logger / lock / errors / context / database / exit_codes
├─ runtime/         registry.py / executor.py
├─ commands/        doctor.py / status.py / cleanup.py / backup.py
├─ adapters/
│  ├─ captcha.py
│  ├─ browser/      session.py / download.py / artifacts.py
│  └─ feishu/       http.py / auth.py / bitable.py / wiki.py / message.py / card.py / client.py
└─ modules/standard/
   ├─ models.py     Demand/StandardInfo/SearchCheck/DownloadResult/ArchiveResult/SendOutcome/
   │                SearchResultItem/StandardSearchResult/MonthlyChange 等
   ├─ rules.py      规范化/精确匹配/版本与文件身份/需求指纹/检索解析/月度比对/PDF 校验
   ├─ pages/        login / search / cart / detail / hosted
   ├─ services/     mapping / demands / login / search / ordering / download / hosted_excel /
   │                archive / writeback / notify / state / cleanup
   └─ workflows/    daily.py / search.py / monthly.py（CLI 与只读比对）/ monthly_live.py（月度查新）/ common.py
tests/              单元/服务/适配器/持久化/工作流/本地 Playwright/命令/运行时测试
└─ fixtures/site/   本地静态测试页面
```

## 任务运行时（P3）

### 任务注册

`app/runtime/registry.py` 用显式 `TaskSpec` 字典登记任务：`daily`、`monthly`、`search`、`doctor`、`status`、`cleanup`、`backup`、`restore`。每个任务声明名称、帮助、参数注册函数、执行函数与是否加锁。处理函数内部延迟导入业务模块，保证 `--help` 不加载配置/日志。

### 统一执行器

`execute_task(task_name, func, use_lock)`：

- 设置 `log_context(task_name=...)`。
- 需要时通过 `run_lock` 获取任务锁（`daily`/`search`/`monthly`/`cleanup`），冲突返回 `5`。
- 捕获 `KeyboardInterrupt` → `130`；`LoginError` → `4`；配置类 `RuntimeError` → `3`；`AppError`/其他异常 → `1`。
- 记录耗时并输出 `task_finished` 结构化摘要事件。

业务工作流不感知锁、计时、退出码映射等通用能力。

### 退出码

| 退出码 | 含义 |
| --- | --- |
| 0 | 成功或无待处理需求 |
| 1 | 存在失败项、待核验项或运行异常 |
| 2 | 参数/子命令错误（argparse） |
| 3 | 配置错误（缺少环境变量/配置非法） |
| 4 | 登录失败（重试后仍失败） |
| 5 | 任务锁冲突 |
| 130 | 被人工中断（Ctrl+C） |

PowerShell 与计划任务仍按 0 / 非 0 判定成功失败。

## daily 业务流程与状态机

### 阶段（demand_items.stage）

`new → ordering → ordered → downloading → downloaded → archiving → archived → writing → written → done`

`ordering` 在**真正下单前**落盘；`archiving/moving` 等归档子状态保存在 `file_archives.status`。

### 单条需求流程

1. 空编号：告警、记录失败。
2. 计算业务字段指纹；同一 `record_id` + 指纹一致且业务已完成 → 跳过业务；仅补发未送达通知；指纹变化则重置条目重新处理。
3. 若文件归档记录已有解析信息（`downloaded/archiving/moving/archived`）→ 跳过检索与下单，复用文件状态。
4. 检索与下单：
   - 正常流程：高级检索 → 筛选校正 → 服务按钮数判定 → 点击服务 → 等待加购提示。
   - `ADDED`：先 `advance_item(stage=ordering)`，再下单；成功后 `ordered`。
   - `REQUESTED`：直接 `ordered`。
   - 恢复时若 stage=`ordering`（上次下单结果不确定）：进入索取记录核验；找到记录 → 继续下载；找不到 → **待人工核验（needs_review）**，不重复下单。
   - stage=`ordered/downloading` 且无归档记录：直接去索取记录继续。
5. 下载：已有本地文件且 SHA-256 匹配则复用；否则下载并保存文件归档记录（含规范化编号、版本、解析编号/名称、文件路径、SHA-256、大小）。
6. 归档（分步持久化唯一标识）：
   - `downloaded` → 校验 PDF（存在/非空/魔数/≤20MB）→ `archiving`；
   - 创建云盘临时文件夹 → 持久化 `upload_folder_token`；
   - 上传文件 → 持久化 `uploaded_file_token`；若本地状态未更新，重跑先在**本应用创建的临时文件夹**内按文件名核验并复用；
   - 移动知识库：先置 `moving` → 获取 `wiki_task_id` 并持久化 → 轮询任务得到 `wiki_node_token/wiki_url` → `archived`；
   - `moving` 且无 task_id（移动响应未知）：按知识库文件名核验；核验不到 → **待人工核验**，不盲目重新移动/上传；
   - 旧版缺少唯一标识的 `archiving`：按知识库文件名核验，核验不到 → 待人工核验。
7. 回写：`writing` → 更新/新增标准检索表（先按原始编号查，未命中再按信息网编号查，避免重复记录）→ 更新需求表完成状态 → `written`、`business_done=1`。
8. 完成通知：独立于业务状态；`notified/notify_state` 记录结果：
   - `SENT` → `notify_state=sent`，按 `record_id+fingerprint` 去重；
   - `FAILED` → `notify_state=failed`，下次运行或历史补发队列重试；
   - `UNKNOWN`（非幂等通知响应丢失）→ `notify_state=unknown`，**不再自动重发**，由状态查询展示待人工确认；
   - 通知失败不影响 `SUCCESS` 业务结果与退出码。

### 幂等与恢复

- **需求级幂等**：`record_id` + 业务字段指纹（规范化标准编号 + 标准名称 + 提交时间；排除 record_id、是否完成、标准链接、created_time 等机器人/系统字段）。
- **文件级幂等**：`identity = 规范化标准编号（含年份）|年份版本`；同标准不同格式视为同一身份，不同年份版本视为不同文件。
- **断点续跑**：状态 `running` 的运行下次启动复用同一 `run_id`；按条目 `stage` 与文件归档状态继续。
- **副作用保护**：下单、上传、移动、创建记录、发送通知均按非幂等操作处理；HTTP 层禁止盲目重试。

### SQLite 数据模型（v2）

| 表 | 关键字段 |
| --- | --- |
| `runs` | id, task_name, started_at, finished_at, status, dry_run, headless, total, ok_count, fail_count, skip_count, review_count |
| `demand_items` | run_id, record_id, std_no, std_no_normalized, std_name, fingerprint, status, stage, business_done, notified, notify_state, error, info_std_no, info_std_name, wiki_url, updated_at；UNIQUE(run_id, record_id) |
| `events` | run_id, record_id, event_type, message, created_at |
| `file_archives` | identity(PK), std_no_normalized, version, resolved_std_no, resolved_std_name, file_name, local_path, sha256, file_size, status, wiki_url, wiki_node_token, upload_folder_token, uploaded_file_token, wiki_task_id, archived_at, updated_at |
| `checkpoints` | run_id(PK), last_record_id, last_stage, updated_at |

迁移：`PRAGMA user_version` 顺序应用；`v0→v1` 建表，`v1→v2` 增列并建索引（`demand_items(record_id/run_id)`、`events(run_id/record_id)`、`file_archives(status)`）。已有数据库迁移前用 SQLite 在线备份 API 生成 `<db>.bak.v<old>`。

## HTTP 重试策略（P2.5）

通知卡片分层：`adapters/feishu/card.py` 构建通用 Interactive Card 2.0（标题/状态色/字段/清单链接/按钮/北京时间，含动态文本脱敏与 Markdown 转义）；`message.py` 提供 `send_text()`/`send_card()` 发送；`modules/standard/services/notify.py` 负责业务状态映射与可读原因；工作流只传业务上下文（标准号、名称、知识库链接、阶段、业务时间），不拼接卡片 JSON。同一轮执行的成功结果在 `workflow.run` 结束时合并为一张成功卡片；失败/待人工处理仍即时逐条发送。

`adapters/feishu/http.py` 的 `RequestMode`：

| 模式 | 适用范围 | 网络异常/超时 | HTTP 429/限流码 99991400 | 408/500/502/503/504 | 其他 4xx/501 |
| --- | --- | --- | --- | --- | --- |
| `SAFE` | 只读查询、幂等写（PUT 更新、DELETE、token 获取、任务轮询） | 重试（tenacity 3 次退避） | 重试 | 重试 | 抛 `BusinessError` |
| `NON_IDEMPOTENT` | 创建记录/文件夹、上传文件、移动知识库、发送群消息 | 抛 `OutcomeUnknownError`，不重试 | 重试（请求被拒绝未执行） | 抛 `OutcomeUnknownError`，不重试 | 抛 `BusinessError` |

`OutcomeUnknownError` 由工作流转为 `NEEDS_REVIEW`（待人工核验）或由通知服务记录 `notify_state=unknown`。

## 日志与异常现场（P3.5）

- 统一 `get_logger(__name__)`；`log_context` 绑定 `run_id/task_name/record_id/standard_no`；`log_event` 输出结构化事件字段。
- `logging.format` 支持 `text`（默认，人类可读）或 `json`（每行一个 JSON）；日志文件 `logs/YYYYMMDD.log`，超过 `logging.retention_days` 的日志在启动时清理。
- 失败现场：`ArtifactService` 在非 dry-run 失败时按配置保存截图与脱敏元数据（URL 去掉查询参数/片段），登录页面（URL 含 login/passport 或匹配登录页前缀）不采集；`artifacts.save_html` 默认关闭；超过 `artifacts.retention_days` 自动清理；采集失败只记日志。
- 日志与异常信息不得包含密码、Token、Cookie、App Secret、Webhook URL。

## 清理策略（P2.5）

`cleanup` 配置：`enabled`（默认 true）、`retention_days`（默认 7）、`remote_temp_folders`（默认 **false**）。

- 仅处理 `file_archives.status='archived'` 且 `archived_at` 早于保留期的记录。
- 本地文件：真实路径必须位于 `paths.downloads` 内才删除；清理后清空 `local_path`。
- 远端文件夹：默认关闭；开启后删除前重新列出文件夹内容，存在任何文件则跳过（禁止递归删除未知内容），仅删除本应用记录在案的 `upload_folder_token` 且为空的文件夹。
- 支持 `cleanup --dry-run` 预览；清理失败只记日志，不影响任务结果。

## 检索与月度查新（P4）

- `search`：只读单条/批量检索。复用 `BrowserSession`、`LoginService`、`SearchPage`、`SearchService`；一次登录、一次检索页准备、逐条检索；结果行解析（编号/状态/原始文本）与规范化精确匹配在 `rules.py`；单条失败隔离；不触达下单、下载、上传、回写、通知与状态库。
- `monthly`（默认）：按原月度 RPA V1.3 对齐——登录后进入「标准托管 → 托管标准管理」导出 Excel，`services/hosted_excel.py` 筛选列 G 为「作废」的行，对列 H 代替标准号执行只读/正式流程：高级检索（现行+未生效勾选，废止不勾选）→ 数量判定 → 点击服务 → 托管/索取下单或复用索取记录 → 下载 PDF → 飞书知识库归档 → 按源编号更新/新增检索表 → 删除源标准托管记录 → 月度群通知。状态机复用 SQLite 记录与 `workflows/common.py` 分步归档；通知与业务完成独立；支持 dry-run 只读检索、断点续跑、幂等与失败隔离。
- `monthly --file/--snapshot/--output/--json`（旧只读比对）：读取标准清单与可选历史快照 JSON，调用只读检索并按 `rules.compare_monthly_record` 输出差异报告（`new / unchanged / version_changed / status_changed / abolished / reinstated / superseded / not_found / multiple / incomplete / error`），不写状态数据库。
- 月度导出 Excel 默认保存到 `paths.monthly_exports`；月度清理保留 31 天（仅本应用导出目录与已归档下载文件，安全范围约束不变）。

## 异常与恢复汇总

- `AppError` 基类：`BusinessError`、`LoginError`、`OutcomeUnknownError`。
- 单条异常隔离：`DailyWorkflow.process` 捕获异常并更新状态，不影响后续需求。
- 登录态失效：`LoginService.recover_if_expired()` 检测页面/frame 跳转登录页后重登，默认最多 2 次，恢复后重试当前需求；恢复失败按登录失败处理。
- dry-run：不初始化数据库、不写状态、不产生现场文件，不执行下单/下载/上传/回写，不实际发送通知。

## 测试策略

- `tests/conftest.py` 注入测试环境变量；不依赖 `.env` 与生产密钥。
- Mock/假对象覆盖适配器、服务、工作流、运行时、命令；`:memory:`/`tmp_path` SQLite；`tests/fixtures/site/` 本地静态 frameset 页面用真实 Playwright Chromium 验证页面选择器与全行提取。
- 真实站点冒烟测试 `RUN_LIVE=1` 才执行，默认跳过。

## 后续扩展点

- 新业务模块：新增 `app/modules/<业务>/`（models/rules/pages/services/workflows），复用 `core` 与需要的 `adapters`；在 `runtime/registry.py` 登记任务，`main.py` 无需改动。
- 新增站点适配：页面对象放对应模块 `pages/`，通用浏览器能力继续复用 `adapters/browser`。
- 扩展文档见 [extension.md](extension.md)，运维见 [operations.md](operations.md)。


## P7–P11 扩展（v0.7.0）

- **统一参数**：`runtime/parameters.py` 的 `ParameterDef` 同时驱动 CLI 参数生成、GUI 动态表单与调度参数解析；`runtime/settings_store.py` 使用 SQLite `app_settings` / `task_params` 持久化（优先级：本次运行 > 任务保存 > 系统设置 > 代码默认），每次运行写入脱敏 `runs.params_snapshot`。`core/config.py` 支持打包后资源目录（`_MEIPASS`）与独立数据目录（`%LOCALAPPDATA%\StandardRPA` 或 `STANDARD_RPA_HOME`），并加载 SQLite 系统设置覆盖。
- **调度**：`scheduler/models.py` 纯函数计算下次/最近计划时间（每天/工作日/每周/每月/月末/闰年）；`scheduler/service.py` 管理 SQLite 计划、实例唯一键、锁冲突持久化排队、错过补执行与一致性检查/修复；`scheduler/windows.py` 延迟导入 pywin32 COM 管理 `StandardRPA-Schedule-Daily/Monthly`。`run-schedule` 触发后复用现有 `execute_task` 与业务工作流。
- **GUI**：`app/gui/` 仅由 `main.py` 之外的 `gui_main.py` / `entry.py` 无参数路径导入，核心与 CLI 不依赖 PySide6。`MainWindow` 通过 `QProcess` 启动 `app.main` 子进程，使用真实退出码、UTF-8 日志流与协作式取消；通过 SQLite `runs` + filelock 任务锁每 2 秒低频识别外部/Windows 调度任务并增量读取日志文件。
- **AI 辅助定位**：`adapters/browser/healing.py` 提供 L1 主定位、L2 备用、L3 SQLite 已验证历史、L4 AI 候选、L5 视觉预留、L6 人工核验；固定本地 JS 提取裁剪脱敏候选，AI 仅返回候选 ID，确定性校验通过且后置校验成功后才写历史；高风险操作抛 `LocatorReviewRequired` 进入现有 `needs_review`。
- **打包**：`packaging/StandardRPA.spec` onedir 打包 PySide6、Playwright driver、主题与配置模板；Chromium 通过 `install-browser` 安装到用户缓存；程序/数据目录分离，升级保留数据。
