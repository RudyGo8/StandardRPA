# 运维手册

本文面向日常值守与故障处理。所有命令默认不访问真实外部系统的场景已标注；`daily` 的 `--dry-run` 仍会读取飞书需求表并登录站点检索，但不会下单、下载、上传、回写或发送通知。

## 1. 常用命令

```powershell
# 日常任务（正式 / 试跑 / 有头）
uv run --no-sync python -m app.main daily
uv run --no-sync python -m app.main daily --dry-run
uv run --no-sync python -m app.main daily --headful --dry-run

# 只读检索（单条 / 批量 / JSON）
uv run --no-sync python -m app.main search "GB/T 19994-2026"
uv run --no-sync python -m app.main search --file .\standards.txt --json

# 月度查新（原月度 RPA 对齐：导出托管清单 → 作废标准替代处理）
uv run --no-sync python -m app.main monthly
uv run --no-sync python -m app.main monthly --dry-run
uv run --no-sync python -m app.main monthly --headful --dry-run

# 月度过期只读快照比对（可选）
uv run --no-sync python -m app.main monthly --file .\standards.txt --snapshot .\snapshot.json
uv run --no-sync python -m app.main monthly --file .\standards.txt --output .\report.json --json

# 离线自检 / 运行状态 / 清理预览
uv run --no-sync python -m app.main doctor
uv run --no-sync python -m app.main doctor --json
uv run --no-sync python -m app.main status
uv run --no-sync python -m app.main status --run-id 3
uv run --no-sync python -m app.main status --failed --limit 20
uv run --no-sync python -m app.main cleanup --dry-run

# 备份与恢复
uv run --no-sync python -m app.main backup
uv run --no-sync python -m app.main restore --from .\backups\state-YYYYMMDD-HHMMSS.db --confirm
```

PowerShell 包装脚本（UTF-8 BOM，支持含空格/中文路径）：

```powershell
.\scripts\run_daily.ps1 -DryRun
.\scripts\run_daily.ps1 -Command search -InputFile .\standards.txt -Json
.\scripts\run_daily.ps1 -Command monthly
.\scripts\run_daily.ps1 -Command monthly -DryRun
.\scripts\run_daily.ps1 -Command monthly -InputFile .\standards.txt -Snapshot .\snapshot.json
.\scripts\run_daily.ps1 -Command doctor
.\scripts\run_daily.ps1 -Command status -Json
.\scripts\run_daily.ps1 -Command cleanup -DryRun
.\scripts\backup_db.ps1
.\scripts\setup.ps1
```

## 1.1 月度查新流程（原月度 RPA V1.3 对齐）

`monthly` 默认执行：

1. 登录标准信息网，进入「标准托管 → 托管标准管理」，导出托管标准 Excel 到 `paths.monthly_exports`（文件名 `托管信息yyyyMMdd_HH_mm_ss.xlsx`）。
2. 解析 Excel（第 2 行起）：仅处理列 G 为「作废」的行，取 A 源标准编号、B 源中文名称、H 代替标准号。
3. H 为空：发送群告警「源标准编号X已作废，代替标准号为空，请注意排查！」，跳过并保留原托管记录。
4. 用 H 做高级检索（现行/未生效勾选、废止不勾选）：多服务告警并跳过；无结果/索取记录未找到发送「源标准号X的代替标准号为Y 标准检索不到，请及时处理」。
5. 单服务点击「服务」后：已加入购物车则托管 3 天 + 索取下单；已在索取列表则直接进入索取记录；之后查询记录、等待下载 PDF（文件名 = 信息网编号 `/` 替换为 `_` + 名称 + `.pdf`）。
6. 上传 PDF 到飞书云盘临时文件夹并移动到知识库父节点；按源标准编号更新检索表为新编号/文本链接，未命中则按新编号兜底查找，仍无则新增（标准名称写源中文名称）。
7. 回写完成后进入托管标准管理按源标准编号查询、勾选并删除原托管记录（自动确认弹窗并核验记录已消失）。
8. 删除成功后发送飞书卡片「月度标准查新｜查新成功」（包含源标准号、代替标准号、知识库与标准检索表按钮、北京时间）；通知失败只影响 `notified/notify_state`，不改变业务成功。

清理：月度正式运行开始时清理超过 31 天的已归档本地文件、记录在案的飞书空临时文件夹（远端开关默认关闭）以及 `paths.monthly_exports` 下超期导出文件；未知文件不删除。

dry-run：只登录、导出并解析 Excel、对 H 做只读检索判断，不下单/下载/上传/回写/删除/发通知，不写状态数据库。

## 2. 状态查询

- `status`：最近运行列表、失败/待人工核验记录数、未送达完成通知数（含结果未知数）。
- `status --run-id <id>`：单次运行统计与逐条需求状态。
- `status --failed`：最新状态为 `failed` 或 `needs_review` 的需求，含 `error`、当前 `stage`。
- `--json` 输出便于脚本解析。查询只读，不启动浏览器、不访问外部系统。

## 3. 异常处理

### 3.1 待人工核验（needs_review）

触发条件：下单响应超时/中断后在索取记录中找不到对应记录；归档上传/移动结果未知且无法按唯一标识或文件名核验；回写新增记录结果未知等。

处理步骤：

1. 用 `status --failed` 或 `status --run-id <id>` 查看记录与 `stage`。
2. 登录站点/飞书人工确认远端实际状态（是否已索取、是否已生成订单、知识库是否已有文件、多维表格是否已有记录）。
3. 若远端未执行：可人工补齐或等待下次运行（重跑会依据阶段再次核验；下单/归档核验仍失败会保持待核验，不会重复执行）。
4. 若远端已成功：人工补全必要数据或按业务规则处理；不要删除 `.cache/state.db` 来“强制重跑”。

### 3.2 通知未送达

飞书群通知已统一为 Interactive Card 2.0；同一轮执行多条成功时合并为一张成功卡片，失败/待人工处理逐条发送；卡片示例、状态颜色与搭建工具预览方法见 [notification-cards.md](notification-cards.md)。表格跳转按钮地址来自 `config/settings.yaml` 的 `feishu.table_demand_url` / `table_library_url`（留空自动隐藏）。若机器人设置自定义关键词，请确保关键词为「标准」「查新」「标准查新」之一。


- `notify_state=failed`：下次运行启动时会自动补发（`retry_pending_notifications`）。
- `notify_state=unknown`：非幂等发送结果未知，不会自动重发；请人工确认群消息是否已送达。
- 失败告警发送失败不影响业务状态；查看日志中的 `飞书告警发送失败` 记录。

### 3.3 断点恢复

- 进程被强制终止时运行状态保持 `running`；下次启动复用同一 `run_id` 继续。
- 需求按 `stage` 续跑：`ordering` 先核验下单；`downloaded/archiving/moving` 复用本地文件与远端 token；`writing` 重试回写；已归档不重复上传；已完成需求不重复执行。
- 若运行被人工中断（Ctrl+C），退出码 `130`，状态在可捕获位置已落盘。

### 3.4 登录态失效

- 运行中检测到页面/frame 跳转登录页时自动重登，默认最多 2 次；登录失败返回退出码 `4` 并发送群告警（dry-run 不发送）。
- 登录态文件位于 `.cache/state.json`；异常时可人工删除该文件后重跑（仅影响重新登录，不影响业务状态库）。

### 3.5 日志与异常现场

- 业务日志：`logs\YYYYMMDD.log`，保留 `logging.retention_days` 天（默认 30）。
- 结构化字段：`run_id`、`task_name`、`record_id`、`standard_no`、`event`、`status`、`duration_ms` 等；`logging.format=json` 可切换 JSON 行格式。
- 失败现场：`logs\artifacts\YYYYMMDD\*.png` 与同名 `.json`（脱敏 URL、record_id、std_no、error_type、stage）；登录页面不采集；保留 `artifacts.retention_days` 天。`artifacts.save_html` 默认关闭。
- 启动脚本日志：`logs\run_daily.log`（每行含时间、退出码与 mode）。

### 3.6 退出码定位

| 退出码 | 含义 | 排查方向 |
| --- | --- | --- |
| 0 | 成功/无需求 | — |
| 1 | 失败/待核验 | `status --failed` 与当天日志 |
| 2 | 参数错误 | `--help` 检查参数 |
| 3 | 配置错误 | `.env` 是否齐全、`settings.yaml` 是否合法，`doctor` |
| 4 | 登录失败 | 验证码 Key、账号密码、站点可达性 |
| 5 | 任务锁冲突 | 已有任务运行，确认无残留进程 |
| 130 | 人工中断 | 下次启动自动续跑 |

## 4. 数据备份与恢复

- 备份：`backup` 使用 SQLite 在线备份 API，写出后执行 `PRAGMA integrity_check`；默认输出 `backups\state-YYYYMMDD-HHMMSS.db`。
- 恢复：`restore --from <备份> --confirm`；恢复前校验备份完整性，若当前数据库存在先另存为 `<db>.before-restore`，恢复后再做完整性检查。
- 迁移备份：数据库版本升级前自动生成 `<db>.bak.v<旧版本>`。
- 恢复后：数据库只代表本地状态；远端已完成的业务不会被回滚。恢复旧库后先运行 `doctor` 与 `status` 核验，再跑 `daily --dry-run` 观察，正式运行会按幂等/远端核验规则避免重复下单或上传。

## 5. 清理

- 预览：`cleanup --dry-run`（只统计候选，不删除、不访问飞书）。
- 实际清理：默认仅清理 `paths.downloads` 内且状态库记录为已归档、超过 `cleanup.retention_days` 的本地文件。
- 远端临时文件夹：`cleanup.remote_temp_folders` 默认 `false`；开启后仅删除记录在案且经列出内容确认空白的文件夹，非空跳过。
- 配置在 `config/settings.yaml` 的 `cleanup` 节。

## 6. 环境自检（doctor）

离线检查：Python 版本、依赖模块、环境变量名是否存在（不输出值）、Chromium 安装路径、下载/日志/现场/数据库目录可写性、SQLite 完整性与版本、磁盘可用空间、daily 任务锁状态。`--json` 可脚本化；存在 `FAIL` 返回非 0。


## 7. 桌面端与调度运维（v0.7.0）

- GUI 中「系统设置 → 修复调度」或 `python -m app.main schedule --repair` 按 SQLite 配置修复 Windows 计划任务；仅检查用 `schedule`。
- 调度实例与排队记录在 SQLite `scheduled_executions`；锁冲突时计划实例进入 `queued`，下次触发补执行，停用计划会显式取消排队实例。
- GUI 运行日志面板清空显示不会删除 `logs\YYYYMMDD.log`；协作式停止写入 `.cache\<task>.cancel`，任务在安全边界/下载等待检查并以退出码 130 结束，超时后清理进程树。
- AI 辅助定位默认关闭；历史定位保存在 SQLite `locator_history`，仅后置校验成功的记录入库；模型密钥只从环境变量读取。
- 打包版数据目录位于 `%LOCALAPPDATA%\StandardRPA`（或 `STANDARD_RPA_HOME`）；备份/恢复命令操作该数据目录的 SQLite。详见 [gui.md](gui.md)、[scheduler.md](scheduler.md)、[ai-locator.md](ai-locator.md)、[packaging.md](packaging.md)。
