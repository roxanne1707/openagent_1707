# PayRecon 改造基线

审查起点 2513814。根目录 api 是 Flask API，ui 是 Vue 3/TypeScript，docker 是 Compose，scripts 是原生启动入口，benchmark 保存合成题与真实调用结果。api/app/http/app.py 构造 Http、Injector、Flask-Migrate 和 Celery。api/internal 下的 router、handler、service、model、task 分别负责路由、鉴权和请求、业务、SQLAlchemy 持久化及后台任务。已有 PostgreSQL、Redis、Weaviate 与回环 llama.cpp 服务；工作台通过 Vue Router 和共享请求客户端访问 API。

|能力|实际实现与复用边界|
|---|---|
|规划|api/internal/core/research/planning.py 的 Plan、Task、run_plan 校验依赖图，最多三线程，失败可改写查询；状态仅在内存，支付任务须额外持久化。线程内不可共享 Flask ORM 会话。|
|检索|retrieval.py 的 advanced_search 在已授权数据集上进行稠密召回、BM25、RRF 和可选交叉编码器重排。资格筛选必须先限定商户、渠道、币种、日期版本，不能只依赖文本相似度。|
|多角色|engine.research 经 service/research_service.py 的结构化 ask 调用 planner、researcher、analyst、critic。现有角色输入是段落和引文，需要结构化记录工具、角色协议及金额权限边界。|
|证据|evidence.registry 保存段落身份和摘要，verify 校验原文引用。无法证明交易关联、账期覆盖或资金等式。新增有符号分录和可复算证据。|
|记忆|memory.Memory 以账户、应用、槽位隔离 SQLite 条目。原主题表无法表达差错复核人、渠道规则版本或到期时间。支付记忆独立建模。|

已有 API 入口在 internal/router/router.py，工作台在 ui/src/views/space/apps/components/ResearchWorkbench.vue。沿用登录账户身份，支付模块单独注册 Flask blueprint、Vue 路由；保留原研究接口和模型。付款指令和任意 SQL 不属于调查工具。

基线命令：从根目录设置 PYTHONPATH=api，运行 api/.venv/Scripts/python.exe -m pytest -q -o addopts= benchmark。当前 22 个用例全部通过（0.36 秒），原 13 项所在的 8 个测试文件仍在。以前的后端回归另有 11 个失败、3 个错误，本次未把它们计入专项通过数。工作树已有其他改动，不纳入本改造。

## 交付顺序和代码边界

1. 在 api/internal/payrecon 内新增标准化、数据仓储和版本规则。保留文件内容、物理行号、业务日、源时间；用整型最小币种单位计算，以租户为索引边界。先测试重复、冲突和回滚。
2. 增加独立对账函数；对订单、支付、渠道分录、批次和银行分别匹配。记录充分性、候选集合和差额。用可独立构造的反例检验误报。
3. 暴露具名只读工具，由后端注入商户范围。添加依赖图和案件报告，区分程序发现、模型解释、反证和人工裁决。
4. 接入受限规则检索、历史经验和小模型，分别验证停用各能力后的差异。启用长任务前测试幂等领取和重启预算。
5. 修改 router.py、ui/src/router/index.ts，新建支付工作台，接入导入、核对、调查和复核。记录每次状态变化，浏览器验收。
6. 在 benchmark/payrecon 增加生成器、独立真值、固定种子、配对实验及原始结果。开发数据与测试数据分开，历史经验不可泄漏测试标签。
7. 在 docs/payrecon 维护部署、数据契约、架构、操作演示及未验证项。

## RecBench 初查

End Close 发布的合成数据包括 ledger、settlement_lines、payouts、bank_statements。Small 也有约 100 万条内部流水，不是微型单元测试。数据卡标注数据为 CC BY 4.0、生成器为 Apache-2.0。发布方区分配对标签、缺报告的拆包与不可判定案例。适合作为匹配层外部评测；调查结论和工单验收仍需自建标签。银行侧公开展示 stmt_line_id、amount_minor、currency、reference、value_date 等字段。尚不能据此宣称其他表已适配或复现发布方成绩。[原始数据卡](https://huggingface.co/datasets/end-close/recbench/blob/main/README.md)
