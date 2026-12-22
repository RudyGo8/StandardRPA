# Windows 原生定时调度（P8）

采用 Windows Task Scheduler 原生计划任务，通过 `pywin32` COM 接口管理；GUI 不常驻内存。计划任务只保存稳定的程序路径与 `run-schedule --id <daily|monthly>`，业务参数保存在现有 SQLite，修改参数无需重建 Windows 计划。

## 1. 计划与默认值

| 计划 ID | Windows 任务名 | 默认配置 | 首次安装 |
| --- | --- | --- | --- |
| `daily` | `StandardRPA-Schedule-Daily` | 每天 09:00 | 关闭，用户主动启用 |
| `monthly` | `StandardRPA-Schedule-Monthly` | 每月 1 日 07:00 | 关闭，用户主动启用 |

> 旧的 `scripts/register_scheduled_task.ps1` 使用任务名 `StandardRPA-Daily` 调用 PowerShell/uv，属于兼容保留的开发脚本；新的 GUI 调度使用 `StandardRPA-Schedule-*` 独立任务名，二者互不覆盖。建议迁移到 GUI 调度后执行旧脚本 `-Unregister` 或由 `scripts/uninstall.ps1` 一并清理。

支持：

- 日常查新：每天 / 周一至周五 / 每周指定日期（任意多天）/ 自定义时间。
- 月度查新：每月 1–31 日或最后一天 / 自定义时间；指定日期不存在时 `skip`（跳过该月）或 `last_day`（当月最后一天）。闰年 2 月 29 日由纯函数按实际月份天数计算；Windows 任务通过按月份拆分的两个 CalendarTrigger 精确表达「存在该日按指定日、缺失时按月末」，不会重复触发。
- 调度配置持久化在 SQLite `schedules` 表；`scheduled_executions` 记录每个计划实例。

## 2. 触发执行链

Windows 计划任务动作（开发环境与打包后分别生成）：

```text
# 开发环境
<venv>\python.exe -m app.main run-schedule --id daily

# 打包后（安装目录变化时一致性检查会报不一致并可通过修复同步）
<安装目录>\StandardRPA.exe run-schedule --id daily
```

触发后依次执行：

1. `run-schedule` 加载 SQLite 计划配置。
2. 检查计划启用状态；未启用直接结束，不执行。
3. 先处理上次因任务锁冲突而持久化排队的实例（不静默丢弃）。
4. 计算当前最近一个计划时段 `latest_slot`，使用 `(schedule_id, slot_key)` 唯一键占用实例，防止同一时段重复执行。
5. 按 `本次运行 > 任务保存 > 系统配置 > 代码默认` 动态解析参数；日常相对日期（今天/昨天/最近7天）按当前北京时间重新计算并写入实例。
6. 参数校验由统一 `ParameterDef` 完成（与 CLI/GUI 同源）。
7. 通过现有 `execute_task` 获取任务锁（同一任务互斥）并设置日志上下文。
8. 调用现有业务工作流（`run_daily` / `run_monthly`），传入 `trigger_source=schedule`、`schedule_id` 与脱敏参数快照。
9. 工作流落库运行结果并按现有规则发送飞书结果卡片（`notify` 参数可关闭）。
10. 释放锁与 SQLite，进程退出；任务计划按退出码判定成功/失败（只读/写操作内部沿用现有幂等与待核验机制）。

任务锁冲突（退出码 5）：实例转为 `queued` 状态并保留解析后的参数，本次退出；下一次该计划触发时优先补执行排队实例，锁释放后继续执行当前时段；若用户停用计划，排队实例显式标记 `cancelled`，不会静默丢弃。自动重试仅限明确安全操作；下单/归档等未知结果继续走现有远端核验与 `needs_review`，不会因调度重试盲目重复执行。

## 3. 运行条件支持范围

计划任务以当前用户 **Interactive Token（交互式登录令牌，普通权限 Limited）** 注册，默认不要求管理员权限，也不保存用户密码。真实支持范围：

| 运行条件 | 是否支持 | 实际行为 |
| --- | --- | --- |
| 已登录 Windows | 支持 | 任务计划到点启动独立进程；GUI 可关闭 |
| 用户未登录 / 已注销 | 不支持 | Interactive Token 不会运行；下次登录后由 Task Scheduler 的 `StartWhenAvailable`（`catch_up_once` 策略）补触发一次 |
| 电脑休眠/睡眠 | 支持（唤醒后） | 休眠期间不执行；唤醒后若开启 `catch_up_once`，Task Scheduler 触发一次，应用按最近时段补执行一次；`skip` 策略不设 `StartWhenAvailable`，不补执行 |
| 电脑关机 | 关机期间不支持 | 开机并登录后同上补执行；未登录不执行 |
| 系统时间变化 | 有限支持 | 应用按当前北京时间计算时段与参数；Windows 触发器依据系统本地时间。建议系统时区保持北京时间；时间大幅跳变可能影响下一次触发时刻，可在设置中重新保存/修复调度 |
| 安装目录变化 | 支持检测与修复 | 计划一致性检查比较 SQLite 中程序路径/参数与 Windows 任务动作，不一致时「修复调度」重新注册 |
| Windows 任务被外部删除/禁用/篡改 | 支持检测与修复 | `schedule` 检查与 GUI「修复调度」按 SQLite 配置重新注册或删除孤儿任务 |
| 注册失败/权限不足 | 反馈真实原因 | COM 错误（如 `访问被拒绝 (0x80070005)`）原样反馈到 GUI/CLI，SQLite 启用状态不写入，避免虚假启用 |
| 多个计划同时触发 | 支持 | 日常与月度使用各自独立任务锁；共享 SQLite 设置 `busy_timeout=10000`。如遇同一任务锁冲突进入持久化排队 |
| 手动任务与定时任务冲突 | 受控 | 手动任务立即返回退出码 5 并提示；定时任务排队，下次调度补执行 |
| 程序执行中异常退出 | 尽力恢复 | 正常异常由工作流落库并退出；强杀时运行记录保持 `running`，下次启动复用 run_id 继续（现有断点恢复）。GUI 识别未持有任务锁的残留 running 状态并提示 |

**未做真实生产验证的项目**：以上 Windows Task Scheduler COM 注册/删除/触发行为在单元测试中用 Fake 后端验证；真实注册、权限不足报错、休眠唤醒补执行、注销后登录补执行、系统时钟变化、计划任务被外部删除后的修复等需按第 7 节在 Windows 实机逐项验证（本次开发未注册真实生产计划任务）。

## 4. 一致性与修复

- `ScheduleService.check_consistency()` 检查：
  - `missing_task`：SQLite 已启用但 Windows 任务不存在；
  - `task_disabled`：Windows 任务被外部禁用；
  - `config_mismatch`：动作程序/参数或注册时 XML 哈希与 SQLite 不一致；
  - `orphan_task`：SQLite 已停用但 Windows 仍存在任务；
  - `unavailable`：当前环境不支持 Windows 计划任务（非 Windows 或缺少 pywin32）。
- 启用/修改/修复时保存注册后的任务 XML 哈希（`schedules.registration_hash`），用于发现外部篡改。
- 修复以 SQLite 为准：启用项重新注册，停用项删除自有任务；修复失败返回真实错误。

CLI：

```powershell
uv run --no-sync python -m app.main run-schedule --id daily
uv run --no-sync python -m app.main schedule             # 检查一致性
uv run --no-sync python -m app.main schedule --repair    # 按 SQLite 修复
uv run --no-sync python -m app.main schedule --json
```

打包后把 `uv run --no-sync python -m app.main` 替换为 `StandardRPA.exe`。

## 5. 数据表（SQLite v3）

- `schedules`：计划 ID、任务名、配置 JSON、启用标记、程序路径/参数、最近时段、最近注册时间、注册哈希。
- `scheduled_executions`：唯一键 `(schedule_id, slot_key)`，状态 `running / queued / succeeded / failed / cancelled`，保存参数快照、时间、退出码、错误。
- `runs` 新增 `trigger_source`、`schedule_id`、`params_snapshot`、`pid`：GUI 通过 `runs` + 任务锁识别定时/后台运行。
- 迁移前自动备份旧库（`state.db.bak.v2`）。

## 6. 测试覆盖（本地 Mock / 临时 SQLite）

`tests/test_scheduler.py` 覆盖：每天、周一至周五、每周指定日期、每月指定日期、月末与闰年、默认关闭、计划启停、修改配置失败保留旧状态、注册失败真实原因、一致性检查各种不一致、修复成功/失败、实例原子去重、未启用不执行、动态参数、错过时段补执行一次、重复触发去重、锁冲突持久化排队与补执行、异常退出记录、月度计划、开发/打包程序路径生成、Windows 掩码转换。所有测试使用 FakeWindows，不访问真实 Task Scheduler 写操作。

## 7. Windows 实机待验证清单

1. 以普通用户在 GUI 中开启日常/月度计划，确认 `Get-ScheduledTask -TaskName "StandardRPA-Schedule-*"` 可见、触发器时间正确、动作为稳定路径。
2. 关闭 GUI 后在计划时间（可临时设 1–2 分钟后）确认独立进程按计划执行并写日志/飞书卡片。
3. 模拟任务运行时手动触发「立即执行」，确认返回锁冲突且定时实例进入 `queued`，下次触发补执行。
4. 模拟锁冲突后停用计划，确认排队实例标记 `cancelled`。
5. 外部删除或禁用计划任务，确认 GUI/`schedule` 报不一致，点击「修复调度」恢复。
6. 权限不足场景（例如受限用户/被组策略限制）确认显示真实 COM 失败原因且开关回退。
7. 触发时机测试：注销用户、睡眠唤醒、关机重启后登录，分别验证 `catch_up_once` 与 `skip` 策略。
8. 移动安装目录后确认一致性检查发现路径不一致并可修复。
9. 打包后的 `StandardRPA.exe run-schedule --id daily` 由真实任务计划启动一次（用测试环境/dry-run 参数避免生产副作用）。
