# StandardRPA 标准查新自动化

轻量级外部标准查新工具，替代原有八爪鱼 RPA：从飞书多维表格读取查新需求，登录标准网站完成检索、下单、下载 PDF，归档到飞书知识库并回写需求表与标准检索表。按需启动，执行完立即退出。

## 技术栈

- Python 3.12 + [uv](https://docs.astral.sh/uv/)
- Playwright（同步 API，Chromium）
- httpx / tenacity / filelock / PyYAML / python-dotenv
- Windows 10/11 + PowerShell 5.1 + 任务计划程序

## 目录结构

```text
app/
├─ main.py                 # CLI 入口
├─ core/                   # config / logger / lock / errors
├─ services/               # browser / captcha / feishu / download
├─ pages/                  # login / search / cart / detail
└─ tasks/daily.py          # 日常查新编排
config/settings.yaml       # 业务配置（URL、表格、目录）
.env / .env.example        # 密钥（.env 已被 gitignore）
downloads/                 # PDF 下载目录
logs/                      # 运行日志
scripts/                   # 部署与运行脚本
docs/                      # 部署文档
```

## 快速开始

首次部署、密钥填写和计划任务详见 [docs/deployment.md](docs/deployment.md)。先复制 `.env.example` 为 `.env` 并填写密钥；业务参数在 `config/settings.yaml`。

```powershell
uv sync
uv run playwright install chromium
uv run --no-sync python -m app.main daily --dry-run
```

## CLI 用法

```powershell
uv run --no-sync python -m app.main daily
uv run --no-sync python -m app.main daily --headful
uv run --no-sync python -m app.main daily --dry-run
```

| 子命令 | 状态 | 说明 |
| --- | --- | --- |
| `daily` | 已实现 | 拉取需求 → 登录 → 检索 → 下单 → 下载 → 知识库归档 → 回写 |
| `monthly` | 未实现 | 调用时提示尚未迁移 |
| `search` | 未实现 | 调用时提示尚未迁移 |

| 参数 | 适用 | 说明 |
| --- | --- | --- |
| `--headful` | `daily` | 有头模式，显示浏览器，便于调试 |
| `--dry-run` | `daily` | 只检索不下单，不回写需求表 |

## 配置

### config/settings.yaml

| 字段 | 说明 |
| --- | --- |
| `site.login_url` | 登录页地址；未登录访问后台会跳转到这里 |
| `site.root_url` | 登录后的后台入口，用于判断登录状态 |
| `feishu.app_token` | 飞书多维表格 app_token |
| `feishu.table_demand` | 外部标准检索需求表 ID |
| `feishu.table_library` | 国家行业外部标准检索表 ID |
| `feishu.wiki_space_id` | 知识库 ID（PDF 归档目标） |
| `feishu.wiki_parent_token` | 知识库父节点 token |
| `feishu.wiki_base_url` | 知识库文档链接前缀 |
| `feishu.upload_folder_name` | 云空间临时上传文件夹名称（每次运行新建） |
| `paths.downloads` | PDF 下载目录，相对路径以项目根为准 |
| `paths.logs` | 日志目录 |
| `paths.state_file` | Playwright 登录状态文件，同时决定锁文件目录 |
| `browser.headless` | 默认无头；`--headful` 可覆盖 |
| `browser.slow_mo_ms` | 每步操作放慢的毫秒数，调试用 |
| `task.hostel_days` | 托管天数，与原 RPA 保持一致 |
| `task.download_timeout_s` | 等待“索取下载”出现的超时秒数 |
| `task.record_wait_timeout_s` | 下单后等待索取记录可查询的超时秒数 |

### .env

| 变量 | 必填 | 说明 |
| --- | --- | --- |
| `RPA_USERNAME` | 是 | 标准网站登录账号 |
| `RPA_PASSWORD` | 是 | 标准网站登录密码 |
| `FEISHU_APP_ID` | 是 | 飞书应用 App ID |
| `FEISHU_APP_SECRET` | 是 | 飞书应用 App Secret |
| `DASHSCOPE_API_KEY` | 是 | 通义千问 API Key，用于验证码识别 |
| `FEISHU_WEBHOOK` | 是 | 飞书群机器人 Webhook，用于运行通知 |

密钥只从 `.env` 读取，不要写进 `settings.yaml` 或代码。

## 设计原则

- **零数据库**：需求与结果都在飞书多维表格，下载文件直接落盘。
- **零常驻进程**：由任务计划每天触发一次，执行完立即退出。
- **按需启动**：无 Web 服务、无监听端口、无后台队列。
- **进程互斥**：filelock 保证同一时间只有一个 `daily` 实例，避免重复下单。
- **配置与密钥分离**：业务配置进 `settings.yaml`，密钥只进 `.env`。
- **PDF 归档**：经飞书云空间 `upload_all` 上传（单文件 ≤ 20MB，超限明确报错），再移动到知识库父节点。

## 日志与产物

- Python 运行日志：`logs\YYYYMMDD.log`
- 启动脚本执行记录：`logs\run_daily.log`
- PDF：`downloads\`
- 登录状态与锁：`.cache\state.json`、`.cache\daily.lock`

## 部署脚本

| 文件 | 用途 |
| --- | --- |
| `scripts/run_daily.ps1` | 设置 UTF-8、定位 uv、执行 daily、记录退出码 |
| `scripts/register_scheduled_task.ps1` | 注册/删除 `StandardRPA-Daily` 计划任务 |

```powershell
.\scripts\run_daily.ps1 -DryRun
.\scripts\register_scheduled_task.ps1 -Time "08:30"
```
