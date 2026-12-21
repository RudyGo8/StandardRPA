# 架构说明

本文描述 StandardRPA 的分层结构、依赖方向、持久化与扩展点。项目保持模块化单体：单机运行、按需启动、执行完即退出，不引入 Web 框架、外部数据库服务、常驻进程或消息队列；本地状态使用标准库 `sqlite3`。

## 分层与依赖方向

```text
app/main.py                            CLI 入口（参数解析、子命令分发）
   │
   └─► app/modules/standard/workflows  流程编排、断点续跑与幂等控制
          │
          ├─► app/modules/standard/services   业务能力
          │      │
          │      ├─► app/modules/standard/pages     站点页面对象
          │      ├─► app/modules/standard/rules     业务规则（纯函数）
          │      ├─► app/modules/standard/models    领域模型
          │      └─► app/adapters/*                 外部系统适配
          │
          └─► app/core                        配置、日志、异常、锁、运行上下文、SQLite 基础设施
```

依赖规则：

- `core` 不依赖任何业务代码。
- `adapters`（浏览器、飞书、验证码）只依赖 `core`，不依赖 `modules` 中的具体业务。
- `pages` 只负责页面交互与页面数据提取，依赖 `adapters/browser`、`core` 和业务模型/规则。
- `rules` 为纯函数，依赖 `models` 与 `core.errors`，不做 I/O。
- `services` 组合 `pages` / `rules` / `adapters` / 状态仓库，实现可复用的业务能力。
- `workflows` 只做步骤编排与状态机流转，不直接写选择器、不直接调 HTTP。
- `models` 只放数据结构与枚举，不依赖其他业务模块。

## 目录结构

```text
app/
├─ main.py                                # CLI 入口（--help 不加载配置）
├─ core/
│  ├─ config.py                           # .env + settings.yaml 延迟加载与校验（get_settings）
│  ├─ logger.py                           # 控制台 + logs/YYYYMMDD.log
│  ├─ lock.py                             # filelock 进程互斥
│  ├─ errors.py                           # AppError → BusinessError / LoginError
│  ├─ context.py                          # TaskContext / ItemResult / TaskResult
│  └─ database.py                         # SQLite 连接与版本化迁移
├─ adapters/
│  ├─ captcha.py                          # 通义千问验证码识别（分类重试）
│  ├─ browser/
│  │  ├─ session.py                       # BrowserSession、wait_frame、登录态文件
│  │  └─ download.py                      # Playwright 下载落盘
│  └─ feishu/
│     ├─ http.py                          # HTTP、分类重试（网络/429/限流码/可重试 5xx）、响应校验
│     ├─ auth.py                          # tenant_access_token 获取与缓存
│     ├─ bitable.py                       # 多维表格通用 API
│     ├─ wiki.py                          # 云盘上传 + 移动到知识库 + 节点查找 + 临时文件夹删除
│     ├─ message.py                       # 群机器人文本消息
│     └─ client.py                        # 组合上述模块并管理 HTTP 生命周期
└─ modules/standard/
   ├─ models.py                           # Demand / StandardInfo / SearchCheck / ArchiveResult 等
   ├─ rules.py                            # 规范化与精确匹配、文件身份（含版本）、判定、校验
   ├─ pages/                              # login / search / cart / detail 页面对象
   ├─ services/
   │  ├─ mapping.py                       # 国标业务飞书字段映射
   │  ├─ demands.py                       # 待处理需求读取
   │  ├─ login.py                         # 登录与运行中登录态有限恢复
   │  ├─ search.py                        # 检索与结果判定
   │  ├─ ordering.py                      # 服务结果等待与托管下单
   │  ├─ download.py                      # 全行匹配、记录核验、PDF 下载
   │  ├─ archive.py                       # PDF 归档与远端节点核验
   │  ├─ writeback.py                     # 幂等回写标准检索表与需求表
   │  ├─ notify.py                        # 群通知（失败不影响业务状态）
   │  ├─ state.py                         # RunStateStore：运行/需求/事件/归档/断点
   │  └─ cleanup.py                       # 已归档文件与飞书临时文件夹清理
   └─ workflows/daily.py                  # daily 流程编排、断点续跑、幂等与清理
tests/                                    # 自动化测试（默认不触达外部系统）
└─ fixtures/site/                         # 本地静态测试页面
```

## daily 业务流程映射

| 步骤 | 编排位置 | 服务/页面 |
| --- | --- | --- |
| 进程互斥 | `run_daily` | `core.lock.run_lock` |
| 打开 SQLite、恢复未完成运行 | `run_daily` | `core.database.Database` + `RunStateStore.begin_run` |
| 补发历史未送达完成通知 | `run_daily` | `retry_pending_notifications` + `NotificationService` |
| 拉取待处理需求 | `run_daily` | `DemandService` + `mapping` |
| 无需求通知 | `run_daily` | `NotificationService` |
| 验证/复用登录态 | `run_daily` | `LoginService` → `LoginPage` → `adapters.captcha` |
| 打开高级检索、校正筛选 | `DailyWorkflow` | `SearchService` → `SearchPage` |
| 检索结果判定 | `DailyWorkflow` + `rules.classify_search_count` | `SearchService.check` |
| dry-run 只读判定 | `DailyWorkflow._process_dry_run` | `TaskContext.dry_run`，不写库、不下单、不下载、不上传、不回写、不通知 |
| 核验不确定下单结果 | `DailyWorkflow` | `OrderService.goto_request_records` + `DownloadService.find_record` |
| 点击服务、等待提示、托管下单 | `DailyWorkflow` | `OrderService` + `rules.classify_service_dialog` + `CartPage` |
| 查询记录并下载 PDF（全行精确匹配） | `DailyWorkflow` | `DownloadService` + `rules.standard_numbers_match` + `DetailPage` |
| 归档知识库（核验远端同名节点） | `DailyWorkflow` | `ArchiveService` + `rules.validate_pdf_for_archive` + `WikiClient` |
| 回写两张表（幂等） | `DailyWorkflow` | `WritebackService` + `mapping` + `BitableClient` |
| 完成通知（独立于业务状态） | `DailyWorkflow` | `NotificationService` + `state.mark_notified` |
| 清理已归档文件/临时文件夹 | `run_daily` | `CleanupService` |

## 运行上下文与结果

- `TaskContext`：一次运行的选项（`dry_run`、`headless`）。
- `ItemResult`：单条需求的 `status`（success / failed / skipped）、`business_done`、`notified`、`error`。
- `TaskResult`：汇总整批 `ItemResult`，提供 `ok_count` / `fail_count` / `skip_count` 与 `exit_code`。
- 通知发送失败时 `ItemResult.notified=False`，业务状态仍为 `SUCCESS`，退出码不受影响。

## 持久化与状态机

SQLite 数据库默认位于 `.cache/state.db`（`paths.database` 可配置），通过 `PRAGMA user_version` 顺序迁移。表结构：

| 表 | 用途 |
| --- | --- |
| `runs` | 任务运行：时间、状态（running/completed/failed）、dry_run、总数与成功/失败/跳过计数 |
| `demand_items` | 单条需求：record_id、标准编号、状态、阶段、business_done、notified、信息网编号/名称、知识库链接、错误信息 |
| `events` | 执行事件：运行、需求、事件类型、消息与时间 |
| `file_archives` | 文件归档：identity（规范化编号 + 版本）、解析后的编号/名称、本地路径、SHA-256、状态、知识库链接与节点、临时文件夹 token、归档时间 |
| `checkpoints` | 断点状态：每个运行最近处理的需求与阶段 |

需求阶段：`new → ordering → ordered → downloading → downloaded → archiving → archived → writing → written → done`。

文件归档状态：`downloaded → archiving → archived`。

- dry-run 不创建数据库、不写任何状态。
- 存在 `status='running'` 的未完成运行时，`begin_run` 复用该运行继续执行；正常结束标记 `completed`，顶层异常标记 `failed`。

## 异常与重试策略

- `AppError` 为应用异常基类，`BusinessError` 表示页面结构、数据或接口业务错误（不重试），`LoginError` 表示登录重试后仍失败。
- `tenacity` 只用于 `adapters/feishu/http.py` 与 `adapters/captcha.py` 的分类重试：网络异常、HTTP 408/429、飞书限流码 99991400、可重试 5xx（500/502/503/504）；其他 4xx、501 等业务错误不重试。
- 飞书 Webhook 响应同时兼容 `code` 与 `StatusCode` 两种成功码字段。
- 安全副作用（下单、上传）不盲目重试：执行前先落盘不确定阶段，重跑时先核验远端结果（索取记录 / 知识库同名节点），确认未执行才再次执行。
- 运行期间登录态失效：`LoginService.recover_if_expired` 检测页面/frame 跳转到登录页后重新登录，默认最多恢复 2 次；恢复后由工作流重试当前需求，恢复失败按登录失败告警。
- `DailyWorkflow.process` 捕获单条异常（`BusinessError` / `PlaywrightError` / 其他 `Exception`），记录日志与状态并返回失败结果，不中断后续记录；`LoginError` 向上交给 `run_daily` 发送登录失败告警并返回 1。
- 清理、通知失败只记录日志，不改变业务结果。

## 清理策略

配置位于 `config/settings.yaml` 的 `cleanup` 节：

- `enabled`：默认开启。
- `retention_days`：默认 7 天。
- `remote_temp_folders`：默认开启。

仅清理 `file_archives` 中状态为 `archived` 且超过保留天数的记录；本地文件要求路径真实位于 `paths.downloads` 内；远端仅删除本次应用记录在案的 `upload_folder_token`。无法确认归属的未知文件/文件夹不清理。

## 测试策略

- `tests/conftest.py` 注入测试环境变量，避免依赖本地 `.env`。
- 业务规则、映射、适配器、服务和工作流均使用 Mock / 假对象，不触达网络、真实飞书和真实站点。
- SQLite 使用 `:memory:` 或 `tmp_path` 临时库，覆盖初始化与迁移。
- `tests/fixtures/site/` 提供本地静态 frameset 页面，用真实 Playwright Chromium 验证页面对象的选择器与全行数据提取。
- `tests/test_live_smoke.py` 默认跳过，需设置 `RUN_LIVE=1` 才访问真实站点，且不覆盖真实下单。

## 后续扩展点（未实现）

- **P3**：任务注册、统一执行器、结构化日志、异常截图；可复用 `TaskContext` / `TaskResult`、`runs` / `events` 表与 `BrowserSession`。
- **P4**：月度查新和单次检索；新增 `app/modules/<业务>/` 或复用 `standard` 模块下的页面与服务，通过 `app/main.py` 增加子命令入口。
