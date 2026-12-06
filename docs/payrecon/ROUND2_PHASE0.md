# PayRecon 第二轮 P0 验收

日期 2026-12-05。起点为 `0f453c0` 及当时工作树内的 PayRecon 中文入口调整。验收在本机合成工单、测试 PostgreSQL、测试 Redis 编号库和回环 Qwen 上执行。

## 冻结基线

| 检查 | 结果 |
|---|---|
| 原专项 | 30 项通过 |
| 后端完整回归 | 2,764 项通过、24 项跳过、11 项失败、3 项错误 |
| 与首轮回归失败测试 ID 比较 | 新增 0 项，消失 0 项 |
| 正式 API 只读抽查 | 真实登录后读取工作台、已关闭工单和原始凭证三个接口。仅保存响应字段名。 |

首轮对账、原始 Agent、消融、离线工单及 RecBench 结果的摘要值记录于 [基线记录](../../benchmark/payrecon/results/phase0-baseline.json)。

后续阶段保留 `GET /payrecon/board`、`POST /payrecon/demo`、`POST /payrecon/imports`、`POST /payrecon/runs`、`GET /payrecon/cases/<key>`、`POST /payrecon/cases/<key>/investigate`、`POST /payrecon/cases/<key>/review`、`GET /payrecon/cases/<key>/evidence/<evidence_id>` 及 `DELETE /payrecon/memories/<key>`。导入沿用 multipart 字段，启动对账沿用 `as_of`、`coverage` 和可选文件摘要数组，复核保留版本及历史证据链接。当前端点兼容性以现有路由矩阵和 API 测试为准。

## 工具执行试验

合成样例由实际 PayRecon 导入与对账生成。JadePay 案例含 USD 400 和 USD 600 两笔出款，另有一条 USD 1,000 入账，缺少能确认归属的参考号。程序在模型调用前检查，该入账未出现在工单已有的银行证据里。CedarPay 案例的银行声明覆盖 6 月 7 日及 9–10 日，6 月 8 日形成缺口。

| 路径 | 实测现象 | 结论 |
|---|---|---|
| OpenAgent 原生 `FunctionCallAgent` | 第一问找到新入账候选，未再请求金额比较。第二问调用了覆盖工具，第三问未调用工具。记录到终止事件，但没有有效完成文本。 | 原生调用可触发实际查询。该模型和模板组合没有通过多步调查验收。 |
| 仅限制输出合法 JSON | 英文和中文试验都出现完成查询后再次选择已执行工具。允许列表拒绝了重复调用。 | JSON 格式约束不足以保证候选动作有效。 |
| 按当前证据约束 JSON Schema | 本地模型在第一问先查出一条此前未见的入账，再把工具返回的实际参考号传给比较工具。第二轮从 PostgreSQL 重载历史，第三问查出 6 月 8 日缺失。三轮均完成。 | 后续优先采用 OpenAgent 模型提供方加受约束的选择循环，由程序核算、绑定证据并生成可复核文本。 |

模型别名为 `qwen-local`，权重 SHA-256 为 `6a1a2eb6d15622bf3c96857206351ba97e1af16c30d7a74ee38970e434e9407e`。温度为 0，每次生成上限 160 tokens，结构化模式每轮至多四次模型决策。模型可以选择尚未执行的工具，比较工具只接受已返回的候选引用。没有把隐藏的入账参考号放进问题。现有结果出现过多余查询，工具选择效率留给后续评测。

原始轨迹：[原生调用](../../benchmark/payrecon/results/phase0-tools.json) · [普通 JSON 英文](../../benchmark/payrecon/results/phase0-structured.json) · [普通 JSON 中文](../../benchmark/payrecon/results/phase0-structured-zh.json) · [受约束中文](../../benchmark/payrecon/results/phase0-schema-zh.json)。

## 持久化和刷新

三轮都写入 OpenAgent PostgreSQL 的 `Conversation` 和 `Message`，工具证据另写入临时 SQLite 样机。重新发起读取请求时，通过账户、工单 ID、会话 ID、消息 ID 校验归属，再从两库读出相同证据。错误账户和错误工单均返回 404。工单业务状态仍为待调查，金额相等的结果明确标记为待人工复核的候选。

样机通过 Flask 测试端点和独立回环 HTTP 读取证据。Chrome 实际打开并刷新证据接口，两次返回 200，凭证内容逐条一致。[浏览器验证轨迹](../../benchmark/payrecon/results/phase0-browser.json)。正式工作台的会话入口、可投递的跨库信箱、失败时的对账恢复都是后续实现项。样机的隔离测试采用注入的合成账户身份，正式接口还要验证真实 Bearer 身份及权限。

## 冻结后续评测口径

- 主测试统一以「已出款，银行未见单独入账」作为起始线索。六组分别对应未到期、覆盖缺口、合并到账、同额已归属、到期仍缺和多候选。
- 计划取 12 个开发案例和 36 个留出案例。留出案例每组 6 个，按模板变体和随机种子隔离。预期处置、证据行、金额和必查事实由评测端保留。
- 比较强规则调查、当前 PayRecon、新系统、同一工具集的固定顺序组。模型组每例运行 3 次。固定模型、工具范围、观察时间和预算，并记录失败及回退。
- 一例通过需要正确处置、关键凭证和金额，证据不足时须正确保留待核。并行报告误确认、引用可追溯、预算和 P50/P95 延迟。P0 的两张样机工单单独记录。

## 复现

在本机部署已启动、回环模型端口为 8091 且专用回归数据库 `llmops_qa_payrecon` 已迁移的环境，从仓库根目录运行。浏览器验证使用本机 Chrome 和现有 Playwright。

~~~powershell
$env:PYTHONPATH=(Resolve-Path api).Path
api/.venv/Scripts/python.exe -m pytest -q benchmark
api/.venv/Scripts/python.exe -X utf8 benchmark/payrecon/phase0_probe.py --mode structured --language zh --out api/tmp/phase0-local.json

$env:PYTHONPATH=(Resolve-Path api).Path + ';' + (Resolve-Path api/tmp/qa).Path
api/.venv/Scripts/python.exe -X utf8 benchmark/payrecon/phase0_probe.py --mode structured --language zh --browser-reload --out api/tmp/phase0-browser-local.json
~~~
