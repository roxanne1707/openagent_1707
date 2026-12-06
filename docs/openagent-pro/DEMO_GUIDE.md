# 演示路线与简历素材

1. 从本机首页登录。账号文件位置见 DEPLOYMENT.md。进入个人空间的 OpenAgent Pro 草稿，打开“研究工作台”。
2. 输入 `Compare the build concurrency limits for Aster Core and Aster Plus. Cite the exact sentences.`。对照两份手册，应分别找到 4 和 12 个并发任务。展开任务、调用和来源，点击引文查看原文。
3. 对照勾选“单 Agent 对照”后的延迟及来源。再问价格；两份手册都未说明价格，检查报告是否明确显示证据不足。
4. 展开“应用研究记忆”，设置回复偏好，重新进入工作台核对，最后删除。使用原工作流“本地回显示例”可验证独立的 LangGraph Start → End 路径。
5. 工作台与报告运行截图见 screenshots/workbench.png 和 screenshots/research-report.png。
6. 输入 `Compare the audit retention periods of Aster Core and Aster Plus. Cite the exact sentences.`。在“必答项核对”找到两项“已回答”，核对 Core 7 天、Plus 30 天并打开引用。对照 benchmark/results/local-research-advanced.json 的历史漏答与 final-experiments.json 的 coverage.items[].trace。浏览器实测截图见 screenshots/coverage-report.png。

简历描述建议：基于 OpenAgent 扩展面向知识库的研究工作台，用 Pydantic 校验任务依赖图，按执行结果有限重规划；将断言绑定到可追溯的 PostgreSQL 文档片段，接入跨账户隔离的结构化记忆。设计 120 道带片段标签的检索实验，对比 RRF 与交叉编码器，并记录真实本地小模型的审查质量和耗时。

面试中可复盘两处实际问题：交叉编码器带来的排序增益与延迟；小模型把不同产品的指标差异误判为矛盾。原有 Flask 平台、知识库与 LangGraph 引擎属于上游。
