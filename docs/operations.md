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

# 月度只读查新（与历史快照比对）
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
.\scripts\run_daily.ps1 -Command monthly -InputFile .\standards.txt -Snapshot .\snapshot.json
.\scripts\run_daily.ps1 -Command doctor
.\scripts\run_daily.ps1 -Command status -Json
.\scripts\run_daily.ps1 -Command cleanup -DryRun
.\scripts\backup_db.ps1
.\scripts\setup.ps1
```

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
