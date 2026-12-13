# PayRecon 部署和恢复手册

在隔离实例使用合成账单验证。实际环境、数据范围和验收状态见[运行记录](../../benchmark/payrecon/next/README.md)。

## 服务和数据边界

```mermaid
flowchart LR
    Finance[财务人员] --> Vue[PayRecon 工作台]
    Vue --> API[OpenAgent Flask API]
    API --> Ledger[(按登录账号划分的 SQLite)]
    API --> Queue[Redis]
    Beat[Celery Beat] --> Queue
    Queue --> Worker[Celery Worker]
    Worker --> Ledger
    Worker --> Tools[只读支付领域工具]
    Tools --> Ledger
    Worker --> Model[回环模型]
    Worker --> PG[(PostgreSQL 登录和会话)]
    Worker --> Rules[版本匹配的规则知识]
```

| 数据 | 权威来源 | 校验方式 |
|---|---|---|
| 原始账单、覆盖、导入质量 | SQLite `files`、`file_coverage`、`file_quality` | 查看同账号、同来源和文件哈希，核对物理行号。 |
| 金额、归属和规则快照 | `entries`、`runs`、`snapshot`、`edges`、`case_match_claims` | 使用最小货币单位和币种核算，同一银行记录不能被不同匹配组重复认领。 |
| 工单和到期复查 | `cases`、`case_recheck_schedule`、`case_rechecks`、`audit` | 比对工单 ID、观察时点、规则快照、当前版本和审核人。 |
| 追问状态及预算 | `case_turns`、`case_turn_steps`、`case_turn_dispatch`、`case_turn_decisions`、`case_turn_auth` | 对照轮次、任务尝试号和登录会话。待同步时已保存的工具记录仍可查询。 |
| 登录和展示消息 | PostgreSQL `account`、`account_session`、`conversation`、`message` | 以固定轮次 UUID 核对消息、会话归属和正文，缺失时从 SQLite 重投。 |

## 隔离运行

沿用 OpenAgent 锁定依赖，先初始化独立 PostgreSQL，再运行 Flask 迁移。为每次验收设置新的 `PAYRECON_STORAGE_ROOT`。`PAYRECON_LOCAL_MODEL_PORT` 只用于回环模型。`PAYRECON_ENABLE_SWEEPER=1` 随 Celery Beat 启动，每 30 秒投递扫描。独立调试可在关闭 Beat 时由已登录账号请求 `POST /payrecon/operations/sweep`。完整合成环境可用 [Windows 验收脚本](../../benchmark/payrecon/next/native_acceptance.py) 建立，并自动停止本次启动的进程。

工作日演示先进入「等待结算」，到期发现银行账单未覆盖才进入「待补资料」。补账使用原工单的 `POST /payrecon/cases/<key>/recheck`，人工结案使用最新工单版本和 `recheck_run`。金额、状态和归属由服务端复算。新增的三个 API 沿用 OpenAgent 登录和 JSON 应答结构。[接口实现](../../api/internal/payrecon/web.py)

| 新接口 | 输入与用途 |
|---|---|
| `GET /payrecon/imports/<source>/<digest>/quality` | 读取当前账号的导入质量和声明覆盖。 |
| `GET /payrecon/operations` | 查看当前账号的轮次计数、积压年龄、派发错误及待复查数量。 |
| `POST /payrecon/operations/sweep` | 扫描当前账号的待派发调查和到期复查。 |

### Linux 与 HTTPS 验收命令

在仓库根目录准备本地 Embedding、重排模型和 tiktoken 词表。拉取验收 Compose 需要的镜像，再生成静态前端和 API 镜像。Compose 将账务服务接入内部网络，只在回环端口发布 HTTPS。验收脚本生成临时证书和测试账号，结束后清理自己创建的容器及卷。生产代理、线上证书和 Cookie 配置单独验收。[镜像来源](https://gallery.ecr.aws/docker/) · [Compose 配置](../../docker/payrecon-acceptance.compose.yaml)

```powershell
docker pull public.ecr.aws/docker/library/postgres:15-alpine
docker pull public.ecr.aws/docker/library/redis:6-alpine
docker pull public.ecr.aws/docker/library/nginx:alpine
docker pull semitechnologies/weaviate:1.39.13
docker build --tag payrecon-acceptance-api:local --file docker/Dockerfile.payrecon-acceptance api
$env:VITE_API_PREFIX='/api'
npm.cmd --prefix ui run build-only
python benchmark/payrecon/next/linux_acceptance.py --app-image payrecon-acceptance-api:local --out <新目录> --ui ui/dist --assets <模型目录> --tokenizers <词表目录>
```

模型目录下需要 `dense` 和 `reranker`，`--weaviate-image` 可指定已预载的等版本镜像。使用 `git archive --format=tar --output <归档路径> <实现提交>` 生成可信源码归档，传给 `--backend-archive` 可在同一 Linux 环境运行普通后端回归。运行目录包含临时凭据，验收交付只取脱敏的 `acceptance.json`。

开放追问可用 `--model-gguf <本机GGUF文件>` 加入 Linux 本地模型。先获得验收指定的 llama.cpp CPU 镜像，再用 `--model-image <镜像摘要>` 固定版本。该配置将模型放入 Worker 共享的内部网络命名空间，通过 `127.0.0.1:18091` 提供接口，权重以只读方式挂载。验收同时执行模型选工具、资金复算、原件追溯、人工关单和重启复查。[模型验收配置](../../docker/payrecon-acceptance-model.compose.yaml) · [llama.cpp 官方镜像](https://github.com/ggml-org/llama.cpp/blob/master/docs/docker.md)

## 故障处置

```mermaid
stateDiagram-v2
    [*] --> QUEUED: 记录轮次及派发意图
    QUEUED --> RUNNING: Worker 获取租约
    RUNNING --> RUNNING: 租约失效后接管
    RUNNING --> FAILED: 执行失败或超限
    RUNNING --> SYNC_PENDING: SQLite 保存结果
    SYNC_PENDING --> SYNC_PENDING: 重投固定消息 ID
    SYNC_PENDING --> COMPLETE: 核对消息与归属
    SYNC_PENDING --> PARTIAL: 核对消息并保留待核说明
```

- **Redis 中断**。检查 `dispatch_errors` 与 `attention_required`。Redis 恢复后核对 Beat 任务，或用同账号手动扫描。对同一轮次 ID 查 SQLite 状态和 PG 消息数。
- **Worker 中断**。核对 `attempts`、租约和已持久化预算。等待原租约失效后扫描。查询失败的模型请求可能已经产生用量，预算按未确认占用保留。
- **PostgreSQL 不可用**。先恢复登录库。对 `SYNC_PENDING` 轮次重投时核对已保存工具记录与同 UUID 的 PG 消息。若已有消息正文或归属不符，保留原件并由管理员核查。`SYNC_PENDING` 工单追问保留只读核查记录，待投影后才能审核候选。
- **模型或规则索引不可用**。固定查账仍用 SQLite。开放问题可退回有限覆盖检查，规则检索可回落到同版本结构化规则。把待核事项交给人工，并记录缺少的证据。

## 备份与回退

1. 在维护窗口停止新请求、Beat 和 Worker，记录未完成轮次、规则版本和备份时间。在隔离副本演练后再用于已有数据。
2. 用 `scripts/payrecon_backup.py backup <账本.sqlite3> <新目录>` 为纳入恢复范围的账本生成在线 SQLite 副本。检查原始文件 SHA-256 和表关系。再用 `restore <备份目录> <新目录>` 验证。
3. 用受控 PostgreSQL 备份方式保存同一恢复点的登录及会话。物理副本要求进程已正常停止以及兼容的 PostgreSQL 版本。测试工具复制的是自己创建的临时集群。迁移版本、架构和账号均应另行核对。
4. 在隔离恢复环境比对 SQLite、PG 消息 UUID、归属和正文后恢复只读访问，最后启用 Worker。若只能从更早时间点恢复，记录缺失轮次和账单区间。从 SQLite 恢复派发，规则索引可由已批准的规则重建。
5. 关闭 Beat 可停止自动扫描。新批次可选自然日规则，历史批次仍按已冻结的工作日日历展示。准备回退时暂停 PayRecon 写入，保留当前 SQLite 和 PostgreSQL 一致恢复点、任务状态与审计证据。工作日账本应由包含资金归属校验的兼容版本接管。恢复后核对待办、凭证、归属和投影消息，再恢复写入。

### 账本写入版本保护

[修复前演练](../../benchmark/payrecon/next/results/calendar-rollback.json)中，旧版 `3d44c9b` 能在新版待复核账本的隔离副本上关单，但缺失两条资金归属，且遗留一条等待记录。自 `badc312` 起，首次由新版 `Store` 打开某一账本时会原子安装持久化写入保护。所有业务表的增删改均要求当前连接注册 `payrecon_writer_v2()`。未注册的旧连接会收到 SQLite 错误，不能继续写。历史原件仍可在隔离副本中读取。[同一副本上的拒写、接管与恢复实测](../../benchmark/payrecon/next/results/calendar-guard.json)

1. 切换前先停写，包括旧 Worker 和扫描任务，按上节备份。只用兼容版打开每份要交接的账号账本。未打开过的历史文件、旧备份和其他目录里的副本不会自行升级。已有错误关单须逐笔核实，保护机制不会补写历史认领。
2. 逐库检查 `SELECT tbl_name,count(*) FROM sqlite_master WHERE type='trigger' AND name GLOB 'pr_v2_*' GROUP BY tbl_name;`。本版为 27 个业务表各 3 个触发器。测试环境可按验收说明对隔离副本跑 `schema_smoke.py`。不要对真实账本提交试验关单。
3. 遇到 `no such function: payrecon_writer_v2` 时停止旧实例。禁止删除触发器或给旧客户端补注册函数来绕过限制。若暂时找不到兼容版本，保持停写，按当前兼容版本和同一恢复点恢复服务。先核对恢复点后的账单、会话、待办、归属和人工审核记录，再启用写入。
4. 这是应用版本兼容保护。它依赖 SQLite 允许在触发器中使用应用注册的函数，不防具有数据库文件修改权限的操作者。正式环境仍须独立验证文件权限、数据库安全配置和两库一致恢复点。

实际权限、TLS、备份留存周期和可恢复窗口由部署方验证。隔离实验计时只覆盖该次合成数据，参见[验收结果](../../benchmark/payrecon/next/README.md)。
