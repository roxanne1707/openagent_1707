# PayRecon 支付清结算异常调查工作台

[第二轮工作台操作](ROUND2_PHASE1.md) · [工单追问与复核](ROUND2_PHASE2.md) · [第二轮留出集评测](ROUND2_PHASE3_BENCHMARK.md) · [架构审查](PHASE0.md) · [首轮实验](BENCHMARK.md) · [首轮验收](ACCEPTANCE.md) · [首轮演示](demo.gif)

[财务工作流深化、验收与复现](../../benchmark/payrecon/next/README.md) · [部署与恢复手册](readiness-operations.md)

商户、渠道、银行分别记账。PayRecon 把同一笔钱在三个系统中的记录连起来，先定位差额，再查发生差异的环节。手续费、换汇和汇总由 Python 确定性计算。模型从有限工具或假设列表选择调查动作，财务人员保留最终裁决权。

## 本机运行

在项目根目录运行已有的 Windows 启动脚本。该脚本依赖已配置的本地 OpenAgent 环境，首次配置参见 [OpenAgent 部署记录](../openagent-pro/DEPLOYMENT.md)。账户、数据库、模型和向量服务在本机运行。登录现有演示账户后访问 [支付工作台](http://127.0.0.1:3000/payrecon)。支付数据存入 api/storage/payrecon，每个账户独立 SQLite 文件，需按业务数据管理备份及文件访问权限。

~~~powershell
docker compose -f docker/docker-compose.yaml up -d --pull never llmops-weaviate
.\scripts\start-local.ps1
Push-Location api
.\.venv\Scripts\python.exe -c "from app.http.app import app; from internal.extension.weaviate_extension import weaviate; from internal.payrecon.knowledge import index; ctx=app.app_context(); ctx.push(); index(weaviate.client)"
Pop-Location
~~~

首次运行或更新合成协议后执行上面的索引命令。依赖可用的本地 Weaviate、MiniLM 模型目录和可选的 Cross-Encoder。数据源中的自由文本只用于展示。结构化支付记录保存在租户数据库，模型服务固定为回环地址，调查工具没有任意 SQL、转账或修改账务接口。

## 演示

1. 点击「导入合成示例」，在「今日待办」分别查看等待结算、待补账单和待调查工单。
2. 选择缺少 6 月 8 日银行账单的工单，下载示例账单并上传。页面会预览 CSV、预填范围并将复查结果写回同一工单。确认后可查看原始凭证与审核记录。
3. 使用工作台「工单」的批次下拉框，可访问首轮生成的手续费、退款及到账异常工单。手续费调查的浏览器复现命令见本页末尾。
4. 已确认的调查案例可在同一商户、渠道、币种、差错类型及规则版本内复用，默认有效期 90 天。评测记录位于独立的 [本机评测页](http://127.0.0.1:3000/payrecon/benchmark)。
5. 点击「试用分笔到账调查」体验一笔出款拆成多笔银行入账的三种情况。可以回看候选金额、已占用凭证的排除原因和 CSV 原始行。[分笔到账复核步骤](ROUND2_PHASE2.md#分笔到账复核)

### 面试演示

用「试用合并到账调查」打开 `PR-P2-PAYOUT-A`。向工单追问是否可能合并到账，打开银行凭证和批次证据，说明为什么 USD 400 与 USD 600 可以关联到同一笔 USD 1,000 的银行入账。以财务身份填写依据、确认匹配并关单。

再用「试用分笔到账调查」打开 `PR-SPLIT-AMBIGUOUS`。一个 USD 600 和两个 USD 400 产生两套等额组合。展示 Agent 如何查候选、代码如何复算，以及财务为何仍需补证才能判断哪笔入账属于该出款。评测页可供回答固定查账与动态追问的效果和成本问题。

## 架构与调用

~~~mermaid
flowchart LR
  UI[Vue 工作台] --> API[Flask 鉴权与租户选择]
  API --> DB[(原始 CSV 与规范分录)]
  DB --> R[确定性三方对账]
  R --> CASE[快照与差错工单]
  CASE --> Q[Celery 调查任务]
  Q --> P[计划与线索驱动补查]
  P --> TOOLS[只读业务工具]
  TOOLS --> CASE
  P --> K[版本过滤的 Weaviate 规则检索]
  P --> L[本地模型与领域专家]
  L --> A[资金复算与反证]
  A --> E[证据化报告]
  E --> H[人工复核及审计]
  H --> M[已确认案例记忆]
  M --> P
~~~

~~~mermaid
erDiagram
  File ||--o{ Origin : contains
  Entry ||--o{ Origin : traces
  Run ||--o{ Snapshot : freezes
  Snapshot }o--o{ Snapshot : evidence_edges
  Run ||--o{ Case : detects
  Case ||--o{ Audit : records
  Case ||--o{ InvestigationClaim : leases
  Case ||--o{ Review : confirms
  Case ||--o| Memory : informs
~~~

Planner 复用 OpenAgent 的 Plan、Task、run_plan；规则检索复用本地编码器、RRF 和重排；原始凭证复用证据登记接口。支付专家的结构化观察、金额裁决、案例记忆及任务领取实现在 api/internal/payrecon。角色共享只读快照，研究端原有工作流保持独立。关联图的每条边保留匹配依据。若批次关联超过调查邻域上限，裁决转入复核。

## CSV 与 API

上传 UTF-8 CSV，单文件上限 24 MB。必填 kind、id、channel、currency、amount、time。货币金额采用十进制文本，时间必须带时区。可选 order、transaction、batch、payout、state、settle_currency、fx_rate、settled_gross。业务日取文件时间的本地日期；匹配和观察时点使用 UTC；费率和截单使用渠道时区。币种精度见 domain.SCALES。手续费、退款和拒付扣款为负值。汇率使用结算币种每原币主单位的比率。合并银行入账可在 payout 列填写多个明确出款 ID 的 JSON 数组，按 CSV 规则转义双引号。金额相同或时间相近只可构成待核候选。

|路径（统一前缀 /payrecon）|作用|
|---|---|
|POST /imports|multipart 字段 source、file 和可选 mapping；映射方向为标准列名到文件列名|
|POST /demo|导入固定种子的合成商户数据，并返回其覆盖声明|
|POST /runs|提交 as_of、coverage 和可选的文件摘要数组 files。每项范围包含 source、channel、currency、from、to|
|GET /board|文件与批次概览。run 和从零开始的 page 选择一批最多 500 条工单|
|GET /cases/{id}|取快照、报告、当前版本与状态历史|
|POST /cases/{id}/investigate|提交异步调查，重复交付按工单及版本领取|
|GET /cases/{id}/evidence/{evidence_id}|按报告引用回看本商户的原始文件行|
|POST /cases/{id}/review|提交整数 version、state、note；更正时附 decision.root_cause 和 decision.evidence_ids|
|DELETE /memories/{id}|删除当前商户对应案例的可复用记忆|

接口沿用 OpenAgent 的 Bearer 登录凭据和响应封装。覆盖区间由操作者声明，是判断缺记录的重要前提。JadePay 和 CedarPay 为虚构渠道，费率、日历和截止时间只用于演示。暂按自然日计算；节假日、商户专属协议、资金准备金、账单更正版本均需要新的规则或数据契约。此版的租户单位为登录账户。多人共用一个商户及跨账户复核需要额外授权模型。

## 本地复现

~~~powershell
$env:PYTHONPATH=(Resolve-Path api).Path
api/.venv/Scripts/python.exe -m pytest -q benchmark
api/.venv/Scripts/python.exe benchmark/payrecon/evaluate.py --live
api/.venv/Scripts/python.exe benchmark/payrecon/audit_cases.py
api/.venv/Scripts/python.exe benchmark/payrecon/rule_baseline.py
api/.venv/Scripts/python.exe benchmark/payrecon/publish_summary.py
api/.venv/Scripts/python.exe benchmark/payrecon/original.py api/tmp/native/upstream/api
api/.venv/Scripts/python.exe benchmark/payrecon/recbench.py --fetch
~~~

原始基线使用另行解压的上游 api 源码，模型、Redis 及本地接口同当前工程；运行次序确保 baseline-input.json 来自同一批测试工单。RecBench 命令只抓取每张表的前 16 KiB。无网络且已有缓存时省略 --fetch。浏览器演示脚本需要 Playwright、Chrome、本机演示账号文件和已启动服务。

### 第二轮留出集

P3 归档轨迹来自本地开发提交 `fb04c96`。当前公开分支可从随仓库提供的轨迹重建报告。用当前代码重跑时，请为新结果保存一份独立协议。以下命令使用本机 8091 端口的 `qwen-local`，把合成样本、真值和新轨迹写入 `api/tmp`。运行一行写一行，可用相同命令续跑。两组使用模型的配置各执行 108 次。

~~~powershell
$env:PYTHONPATH=(Resolve-Path api).Path
api/.venv/Scripts/python.exe -X utf8 benchmark/payrecon/phase3_report.py --export-dir api/tmp/phase3-fixtures
api/.venv/Scripts/python.exe -X utf8 benchmark/payrecon/phase3.py --split heldout --out api/tmp/phase3-rerun.jsonl
~~~

冻结协议核对源文件原始字节、模型元数据、输入和真值摘要。若在源码版本相同、换行方式不同的工作区复跑，可以在新的输出文件里记录另一份协议。导出的输入与真值摘要应与已交付的协议一致。

~~~powershell
$env:PYTHONPATH=(Resolve-Path api).Path + ';' + (Resolve-Path benchmark/payrecon).Path
@'
import json
from pathlib import Path
from phase3 import PROTOCOL, build_protocol, execute
from phase3_report import load_trials, summarize

protocol = build_protocol()
reference = json.loads(PROTOCOL.read_text(encoding="utf8"))
for key in ("model", "temperature", "settings", "inputs", "schedule_seed"):
    assert protocol[key] == reference[key], key
path = Path("api/tmp/phase3-replay.jsonl")
Path("api/tmp/phase3-replay-protocol.json").write_text(json.dumps(protocol, indent=2), encoding="utf8")
execute("heldout", path, protocol)
print(summarize(load_trials(path, "heldout", protocol), protocol))
'@ | api/.venv/Scripts/python.exe -X utf8 -
~~~

执行 `phase3_report.py` 会从交付的两组轨迹重建 Markdown 和独立评测页面的数据。用户可以通过待办、工单、原始凭证和人工复核完成操作，内部对照结果集中在 [评测记录](http://127.0.0.1:3000/payrecon/benchmark)。
