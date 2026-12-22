# Changelog

本项目遵循 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/) 格式。

## [0.7.0] - 2026-12-22

### Added

- 飞书群通知升级为 Interactive Card 2.0（`msg_type=interactive`）：
  - 新增通用 `adapters/feishu/card.py`（标题/状态色/字段/按钮/北京时间、Markdown 转义、动态文本脱敏与长度控制），`MessageClient` 新增 `send_card()` 并保留 `send_text()`；
  - `NotificationService` 保持原有业务方法接口兼容，统一映射日常/月度成功、失败、待人工处理、无新增需求卡片；支持可选 `demand_table_url`/`library_table_url` 配置与知识库按钮；
  - 工作流传入标准名称、知识库链接、失败阶段与业务时间；部分成功（已归档但后续失败）展示实际失败原因及已完成归档结果；
  - 通知补发使用 `events` 业务完成时间恢复原始业务时间；新增可选配置 `feishu.table_demand_url` / `feishu.table_library_url`；
  - 同一轮执行的多条成功结果合并为一张绿色成功卡片（清单内逐条附知识库链接）；单条成功保持单条卡片，失败/待人工处理仍逐条发送；待补发成功通知同样按批次合并。
  - 新增 [通知卡片示例与预览文档](docs/notification-cards.md) 与原型图，补充卡片、按钮、脱敏、补发与工作流联动测试。
  - 日常查新检索增加标准名称辅助字段：多条结果编号无法唯一匹配时，用需求表「标准名称」对结果名称做前缀匹配（支持中英文、忽略大小写/空白），唯一命中则继续，否则待人工处理。

### Fixed

- 修复打包版 Playwright 自动将浏览器目录指向包内 `.local-browsers` 导致 Chromium 启动失败的问题：冻结运行时显式使用 `install-browser` 安装的用户缓存目录，并新增 `browser-check` 启动自检命令。

### Added（P7–P11）

- **P7 动态参数**：`app/runtime/parameters.py` 统一 `ParameterDef` 模型（string/integer/boolean/date/time/select/file/directory），CLI/GUI/调度共用同一份日常与月度参数定义、校验、条件显示与脱敏快照；日常支持全部/今天/昨天/最近7天/自定义范围（北京时间、含首尾）、最大数量、无头、模拟、通知开关；月度支持最大数量、无头、模拟、通知并保持只读快照比对独立；SQLite v3 持久化 `task_params` / `app_settings`，优先级为本次运行 > 任务保存 > 系统设置 > 默认，支持恢复默认。
- **P8 Windows 调度**：`app/scheduler` 原生 Task Scheduler（pywin32 COM 延迟导入）支持每天/工作日/每周多日/每月指定日或最后一天（缺失日期跳过或月末、闰年）、计划启停默认关闭、真实失败原因与状态回滚、SQLite 与 Windows 一致性检查/修复、计划实例原子去重、动态参数、错过补执行一次、锁冲突持久化排队与下次补执行；新增 `run-schedule`、`schedule` 命令；Windows 任务名 `StandardRPA-Schedule-Daily/Monthly`。
- **P9 桌面 GUI**：PySide6 + QSS 单窗口桌面助手（840×600、高 DPI、统一设计令牌与 SVG 图标），复用 `TaskCard` 展示日常/月度卡片、定时开关/周期/日期/时间/下次执行、参数配置与系统设置弹窗、正式运行风险提示与首次确认、运行日志面板（语义颜色、暂停滚动、清空显示不删文件、2000 行上限、打开日志目录）；`QProcess` 独立任务进程、UTF-8 实时输出、真实退出码、协作式取消（取消标记 + 下载等待检查 + 超时进程树清理）、关闭确认、外部/定时任务识别与重开恢复状态；底部运行状态/启用计划数/版本。
- **P10 AI 辅助元素定位**：`app/adapters/browser/healing.py` 公共定位器 L1 原始 → L2 备用 → L3 已验证历史 → L4 AI DOM 语义候选 → L5 视觉预留接口 → L6 人工核验；AI 只返回候选 ID，本地固定 JS 裁剪脱敏候选（不含选择器/完整 DOM/截图），提示词防注入，结构化 JSON 校验；确定性校验唯一性/可见/可用/业务语义/标准编号/操作后置条件，历史仅在后置校验通过后落库；低风险动作白名单与高风险操作拦截（抛 `LocatorReviewRequired` 进入 needs_review）；超时/异常/错误候选降级与连续失败熔断；接入 SearchPage 查询框与检索按钮、DetailPage 查询字段/输入框/按钮/索取记录表格。
- **P11 EXE 打包部署**：PyInstaller onedir 配置与 `build_exe.ps1`、`init_install.ps1`、`uninstall.ps1`；同一 `StandardRPA.exe` 双击 GUI/带参数 CLI；程序目录与 `%LOCALAPPDATA%\StandardRPA` 数据目录分离，支持 `STANDARD_RPA_HOME`、中文/空格路径、非管理员、Chromium 通过 `install-browser` 安装到用户缓存；升级保留配置/数据；新增 `install-browser` 命令、打包文档与 GUI/调度/AI 文档。
- 测试新增参数、设置覆盖、调度、GUI/进程、AI 定位、数据库 v2→v3 迁移与取消/通知限制等覆盖；所有测试仅使用 Mock、本地静态 HTML、临时 SQLite 与隔离配置，不注册真实计划任务、不发送真实通知。

## [0.6.0] - 2026-12-22

### Added

- 按原八爪鱼月度 RPA「月度AI外部国行标准查新（系统Excel下载 V1.3）」对齐 `monthly` 默认流程：
  - 新增 `HostedPage`：托管标准管理导出 Excel、按源标准编号查询/勾选/删除并处理原生确认弹窗与核验；
  - 新增 `hosted_excel.load_abolished_rows`（openpyxl 只读解析导出 Excel，筛选列 G 为「作废」，读取 A/B/H 列）；
  - 新增 `workflows/monthly_live.py`：作废替代检索、多服务/无结果告警、托管 3 天+索取下单/复用索取记录、下载、飞书知识库归档、按源编号回写检索表、删除旧托管记录、月度通知；
  - 月度状态机接入 SQLite（任务名隔离、指纹、阶段、待补发通知、文件归档复用、dry-run 只读检索）；
  - 新增月度配置 `paths.monthly_exports`、`monthly.*`（清理 31 天、导出/记录/下载超时）；`run_daily.ps1 -Command monthly -DryRun` 支持；
  - 新增共享 `workflows/common.py`（阶段常量、文件哈希、分步归档、清理与月度导出清理）并让 daily 复用；
  - 飞书回写新增 `WritebackService.record_monthly_result`（源编号查找、替代编号兜底、文本链接仅为代替标准号、新增标准名称为源中文名称）与 `get_completed_item`/待补发通知按任务名过滤；
  - 新增月度文案通知方法、`RecordNotFoundError` 与 `save_download_suggested`（沿用服务端扩展名）。
- 新增月度工作流、托管 Excel、飞书回写、通知文案与本地 `HostedPage` 夹具测试（共 204 passed，2 skipped）。

### Changed

- `monthly` 默认执行原月度 RPA 对齐流程；`monthly --file/--snapshot/--output/--json` 保留为旧版只读快照比对。
- 月度流程完成通知改为在删除旧托管记录成功后发送；检索无结果/索取记录缺失显式按「检索不到」告警；清理遵循项目安全边界（仅清理归属明确内容）。
- 版本升至 0.6.0，新增 openpyxl 依赖；文档更新 README、AGENTS、架构、业务规则、部署、运维与性能说明。

## [0.5.0] - 2026-12-21

### Added

- P2.5 可靠性：
  - 飞书 HTTP 按只读/幂等与非幂等分类（`RequestMode`）：非幂等写遇到网络异常/超时/5xx 抛 `OutcomeUnknownError`，仅限流等确定未执行场景重试。
  - 归档改为分步持久化唯一标识：临时文件夹 token → 文件 token → 迁移 task_id → 知识库节点；重跑按文件夹内容/任务/节点逐级核验。
  - 新增 `needs_review` 待人工核验状态（下单/上传/移动结果无法确认时不重复执行）与 `notify_state`（sent/failed/unknown）。
  - 需求业务字段指纹（规范化编号 + 名称 + 提交时间，排除机器人/系统字段）：内容变化后不再被误跳过。
  - SQLite v2 迁移：指纹、通知状态、归档 token、运行任务名、待核验计数与查询索引；迁移前自动备份；`advance_item` 单事务更新阶段/断点/事件；提供 `backup_database` / `restore_database`（完整性校验）。
  - 下载文件名安全处理（Windows 保留名/非法字符/长度）与 `.part` 原子落盘；PDF 魔数校验。
  - 远端临时文件夹清理默认关闭；删除前列出目录内容，非空跳过；`cleanup` 支持 `--dry-run` 预览与统计。
- P3：`app/runtime` 显式任务注册表与统一执行器（锁、计时、日志上下文、异常→退出码、摘要）；新增退出码常量（配置 3 / 登录 4 / 锁 5 / 中断 130）。
- P3.5：结构化日志（文本/JSON、run_id/task_name/record_id/standard_no/event/status/duration_ms 等字段）、日志保留清理、失败现场截图与脱敏元数据（登录页跳过、可配置保留期）。
- P4：`search` 只读单条/批量检索（结果行解析、状态、精确匹配、JSON 输出）；`monthly` 只读快照比对（new/unchanged/version_changed/status_changed/abolished/reinstated/superseded/not_found/multiple/incomplete/error，不自动覆盖历史）。
- P5：`doctor` 离线自检、`status` 状态查询、`cleanup` 清理命令、`backup` / `restore` 命令；PowerShell `_common.ps1`、`setup.ps1`、`backup_db.ps1` 与 `run_daily.ps1` 扩展命令支持；`scripts/benchmark.py` 本地基准。
- P5.5：新增运行时、命令、日志、现场、检索/月度、故障注入等测试；CI 扩展为 Ubuntu + Windows 矩阵，增加锁文件检查、Windows PowerShell 语法检查与覆盖率统计。
- P6：目录/配置/文档治理：更新 README、AGENTS、架构、业务规则、部署、运维、扩展、性能文档；`.gitignore` 忽略 `backups/`。

### Changed

- `run_daily` 任务锁改由统一执行器获取；登录失败退出码改为 4（PowerShell/计划任务仍按 0/非 0 判定）。
- `NotificationService` 返回 `SendOutcome`（sent/failed/unknown/skipped），通知结果未知不再自动重发。
- 浏览器默认开启 HTTPS 证书校验的配置项保持不变；归档/回写/通知均在状态机中显式落盘后再执行副作用。

## [0.4.0] - 2026-12-21

### Added

- P1.5 业务正确性：`DetailPage` 读取全部数据行；标准编号规范化（NFKC、连字符统一、去空白、大写）后精确匹配，禁止双向子串误匹配；标准文件身份包含年份版本。
- 配置延迟初始化：`get_settings()` 懒加载缓存，无 `.env` 时 `python -m app.main --help` 可正常执行。
- 运行期间登录态失效恢复：`LoginService.recover_if_expired()`，默认最多 2 次，恢复失败按登录失败处理。
- 分类重试：飞书/验证码适配层区分网络异常、429、限流码 99991400、可重试 5xx（500/502/503/504）与不重试的 4xx/501。
- P2 持久化：标准库 `sqlite3` 状态库（`paths.database`，默认 `.cache/state.db`），表 `runs` / `demand_items` / `events` / `file_archives` / `checkpoints`，按 `PRAGMA user_version` 迁移。
- 需求级 + 标准文件级双层幂等；任务中断后断点续跑；不确定的下单/上传结果先核验远端（索取记录 / 知识库同名节点）再继续。
- 下载文件 SHA-256 校验复用；回写按原始编号与信息网编号双重查找避免重复记录；完成通知去重与失败补发队列。
- 可配置清理策略（`cleanup.*`）：仅清理已归档、超过保留天数且归属明确的本地下载文件与记录在案的飞书临时上传文件夹。
- HTTPS 证书校验默认开启（`browser.ignore_https_errors` 默认 `false`）。
- 业务规则与筛选差异文档 [docs/business-rules.md](docs/business-rules.md)。
- 新增测试覆盖重复需求、同标准多需求、不同版本、下单超时核验、下载后中断、上传后数据库未更新、回写失败重跑、通知失败补发、登录态失效、飞书限流/网络重试、任务锁、dry-run 无副作用、数据库初始化与迁移。

### Changed

- 运行模式由“直接处理”改为“状态机 + 持久化编排”，dry-run 不初始化数据库、不写状态。
- 业务完成状态与完成通知状态独立持久化；通知失败不改变成功结果与退出码。
- 浏览器默认开启证书校验。

## [0.3.0] - 2026-12-21

### Changed

- 工程化重构：按 `core / adapters / modules` 分层，daily 工作流编排与业务服务拆分。
- 飞书客户端拆分为认证、HTTP、多维表格、知识库、消息通知模块；国标业务字段映射集中到 `services/mapping.py`。
- 页面对象只保留页面交互与数据提取，业务判定集中到 `rules.py`。
- 移除 `_DRY_RUN` 全局状态，引入 `TaskContext` / `ItemResult` / `TaskResult`。
- 通知发送失败不再影响已完成业务状态；dry-run 下不发送任何飞书消息。
- 配置加载与校验保持集中在 `app/core/config.py`。

### Added

- 登录失败群告警（与原流程一致，dry-run 下不发送）。
- 飞书 Webhook 响应兼容 `code` 与 `StatusCode` 两种成功码字段。
- 浏览器启动失败时释放 Playwright 资源。
- Ruff 检查/格式化配置与 GitHub Actions CI。
- 回归测试覆盖：无待处理需求、标准编号为空、检索为空/多结果、标准编号不匹配、已经索取、正常下单、PDF 下载失败、飞书上传失败、飞书回写失败、消息发送失败、dry-run、单条失败隔离；本地静态页面测试检索与索取记录提取。
- 架构文档与重构基线文档。

### Removed

- 旧目录 `app/services/`、`app/pages/`、`app/tasks/`。

## [0.2.0] - 2026-12-21

### Added

- 飞书云盘/知识库归档：PDF 上传应用云盘临时文件夹，移动到知识库父节点并轮询任务结果。
- 「国家行业外部标准检索表」按原始标准编号更新或新增记录（文本链接指向知识库）。
- 检索完成后发送飞书群成功通知。
- 单元测试覆盖飞书归档/回写逻辑（不联网）。

### Fixed

- 高级检索、结果检索、索取记录查询均改为等待 mainFrame 导航事件，修复连续处理多条需求时读到上一页结果的问题。
- 高级检索检索无结果时按页面文本「没有找到任何记录」判断，避免空结果表等待超时。
- 托管弹窗的「托管时间」按输入框填写，购物车同时勾选「托管」和「索取」两行，与八爪鱼原流程一致。
- 索取记录查询改为轮询等待下单结果出现，不再固定等待。

## [0.1.0] - 2026-11-27

### Added

- 初始化项目：uv + Python 3.12 工程结构，配置、日志、进程锁与异常类型。
- 日常查新任务：登录、标准检索、下单、PDF 下载、飞书回写。
- 飞书多维表格集成：读取待处理需求、回写检索结果、发送群通知。
- Windows 任务计划部署：日常启动脚本、计划任务注册脚本与部署文档。
