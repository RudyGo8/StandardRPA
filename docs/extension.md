# 扩展指南

## 新增一个任务

1. 在 `app/modules/<业务>/workflows/` 实现流程函数，返回退出码；业务服务与页面放在同模块 `services/`、`pages/`。
2. 在 `app/runtime/registry.py` 的 `get_tasks()` 中添加 `TaskSpec`：
   - `name`、`help`、`run`（内部延迟导入模块，避免 `--help` 加载配置）、`add_arguments`、`use_lock`。
3. 在 `scripts/run_daily.ps1` 的 `ValidateSet` 与参数拼装中按需加入新命令（如希望脚本支持）。
4. 补充单元测试（服务/工作流/命令）与文档；不需要修改 `app/main.py`。

任务函数只包含业务流程；加锁、计时、日志上下文、异常→退出码由 `runtime.executor.execute_task` 统一处理。

## 新增一个网站适配/页面

- 通用浏览器能力放 `app/adapters/browser/`；具体网站页面对象放对应业务模块 `pages/`，只做页面交互与数据提取（定位必须用真实浏览器或 `tests/fixtures/site/` 本地页面验证）。
- 页面返回结构化数据；业务判断/匹配/解析规则放 `rules.py` 纯函数，便于单测。
- 复用 `BrowserSession`、`wait_frame`、`save_download`、`ArtifactService`；不要在任务代码中临时 `sync_playwright()`。

## 新增一个业务模块

```text
app/modules/<name>/
├─ models.py       领域模型（dataclass / 枚举）
├─ rules.py        纯业务规则
├─ pages/          页面对象
├─ services/       业务能力（组合 pages/rules/adapters）
└─ workflows/      流程编排
```

- 公共外部适配放 `app/adapters/`（只依赖 `core`），不要依赖具体业务模块。
- 业务状态持久化可复用 `core.database.Database`（版本化迁移）与模块内状态仓库模式。
- 副作用操作遵循：执行前落盘状态、远端唯一标识持久化、结果未知转待人工核验、禁止盲目重试；HTTP 调用使用 `RequestMode` 分类。

## 复用现有运行框架

- 任务入口：`registry.TaskSpec` + `executor.execute_task`。
- 运行上下文/结果：`core.context.TaskContext` / `ItemResult` / `TaskResult`。
- 日志：`get_logger` + `log_context` + `log_event`；异常现场 `adapters.browser.artifacts.ArtifactService`。
- 配置：在 `config/settings.yaml` 增加真正需要运维调整的字段，并在 `core.config.Settings` 中集中读取与校验；密钥只放 `.env`。
- 只读查询/备份/清理类命令可复用 `commands/status.py`、`commands/backup.py` 的模式；默认只读、不启动浏览器。

## 编写测试

- 不访问真实站点/飞书/生产密钥；`tests/conftest.py` 注入测试环境变量。
- 纯规则 → `test_*` 直接断言；服务/工作流使用假对象（参考 `tests/test_daily_workflow.py`）；数据库使用 `:memory:` 或 `tmp_path`；页面对象使用 `tests/fixtures/site/` 本地静态页面。
- 真实站点测试放 `tests/test_live_smoke.py`，必须由 `RUN_LIVE=1` 显式开启，且只读。
- 修改后执行：`ruff format --check .`、`ruff check .`、`compileall`、`pytest -q`。


## 扩展新任务/元素（v0.7.0）

- 新增任务：在 `app/runtime/registry.py` 增加 `TaskSpec`（含 `label`、`description`、`icon`、`schedule_kind`、`parameters`），CLI 参数由 `add_parameter_arguments` 自动生成；如需要 GUI 卡片调度，在 `scheduler/models.py` 的 `DEFAULT_SCHEDULES` 与 `TASK_FOR_SCHEDULE` 登记默认计划和任务映射，并在 `app/main` 的 run-schedule 执行分支补充工作流调用；`app/scheduler/service.py` 的 `default_runner` 负责按 task_name 调用。
- 新增页面元素定位：在页面对象中定义 `LocatorSpec`（key、中文语义、主/备用定位、动作、风险、关键词、允许标签、上下文、预期结果），通过 `LocatorResolver.locate()` 获取 `ResolvedLocator`，操作后调用 `confirm(ok)` 做后置校验；低风险动作需在白名单 `AUTO_HEAL_ACTIONS`，高风险动作禁止自动替换。
- 新增系统设置：在 `app/runtime/settings_store.py` 的 `SETTING_DEFS` 加定义，并在 `core/config.py` 的 `_SETTING_OVERRIDES` 映射到 `Settings` 属性（保持密钥只从环境变量读取）；GUI 设置弹窗会按 section 自动生成字段（`internal` 不显示）。
- 新增 GUI 样式：只使用 `app/gui/styles/theme.py` 颜色令牌与 `theme.qss`，图标放 `app/gui/assets/*.svg`，禁止页面硬编码颜色或使用 Emoji 作为功能图标。
