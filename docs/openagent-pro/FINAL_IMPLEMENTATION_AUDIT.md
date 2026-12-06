# OpenAgent Pro 本机研究验收 · 2026-12-04

## 可复核范围

以本机已部署的合成 Aster 手册、授权演示账户、本地 Qwen 和 Weaviate 验收。阶段一提交 1a68d02，阶段二提交 0f0d7f6，阶段三提交 bae6a2c。功能前基线为 4445f4d。阶段四的代码与记录与本文件同一提交。

| 能力 | 入口与执行证据 | 验收边界 |
|---|---|---|
| 动态规划 | engine.research → planning.run_plan；真实报告包含 planner、researcher 和任务历史。E3 的故障注入实际触发一次改写 | 未进行跨进程续跑 |
| Advanced RAG | RetrievalService.search_in_datasets → advanced_search → Weaviate → RRF → 本地重排；E1 在实际数据服务测试 4 题 | 120 题扩展实验在本地离线索引运行 |
| 多角色 | research_service.run_studio → engine.research → review；真实多角色调用含 planner、两次 researcher、analyst 和 critic | 使用同一个本地模型，两个比较题没有显示多角色质量优势 |
| 可信研究 | evidence.registry → verify；工作台点开引文后进入原文片段路由 | 引文核对不验证文档本身真实性 |
| 分层记忆 | scoped_memory → Memory.recall / episode；实际报告带回账户的简洁偏好，E5 验证跨实例召回 | 长期存储为有限主题与显式偏好 |
| 答案完整性 | completeness.requirements / validate；E6 回放、四次真实比较请求、浏览器原题都验证了覆盖状态 | 当前识别两个属性及 2–4 个拉丁字母命名对象，开放域、复杂条件和单位换算尚未验证 |

## 原始失败与修复

原来只有 Plus 30 天能逐字追溯，Core 7 天在已召回资料中被漏答。新流程先核对对象与属性，优先直接抽取当前证据中的原句，只有缺证据的项才发起检索。编号稳定，补答重新验引文。互不相容的数值列为冲突，移除受到冲突证据影响的单边结论。预算不足或定向检索异常时保留未完成状态和原因。正常报告中可查看每项证据、状态、修复轨迹和调用计数。

默认至多一轮，新增查询和补答文本合计上限 512 个 cl100k_base token；每个缺失项最多补检索一次。补全本身没有额外生成模型调用。此预算不含首次规划、研究、检索编码器等整条链路的消耗。模型服务的一次驻留内存快照为 1101.3 MiB，未测峰值、持续并发和多租户吞吐。

## 产品与测试证据

- 专项命令在项目根目录设置 PYTHONPATH=api 后运行 `api/.venv/Scripts/python.exe -m pytest -o addopts= -q benchmark`。最终 22 项通过。覆盖完整初稿、漏答、一方缺证据、冲突、双缺证据、重检索合并、预算耗尽、超时、中文问法和真实响应回放。
- 用本机无头 Chrome 登录，在工作台运行比较题，断言两项已回答、Core 7 天及 Plus 30 天均显示。点击引文及来源链接，浏览器到达文档片段页，未捕获页面异常。复核脚本为 benchmark/verify_studio.py，截图为 screenshots/coverage-report.png。另一次浏览器测试核对了并发构建 4 和 12。
- E1 到 E6 的模型参数、样本、耗时、token 和成功条件见 BENCHMARK_REPORT.md。公网邮件、云沙箱、云模型、生产环境及负载测试不在本地结果中。长任务恢复设计及延期依据见 ARCHITECTURE.md。

## 后端回归

最终在独立 QA PostgreSQL 库执行全目录收集，2762 项通过、11 项失败、3 项错误、24 项跳过，57.67 秒。20 项外部云沙箱集成用例显式跳过，另有 4 项原有跳过。登录、真实 HTTP 研究、检索服务和浏览器属于本地实际集成验收。

逐项对比 api-original-final.log 与 api-modified-final.log，原版和上一轮均有 11 项失败、3 项错误。本轮 14 个失败/错误的用例 ID 和状态完全相同，新增 0。未解决项包括原有沙箱适配、入口/代理、日志、时区以及公共应用/工作流测试数据。逐项名单与四次结果摘录见 benchmark/results/backend-regression.json。

第一次用本机高级检索配置跑离线回归，额外出现 4 项默认配置断言失败。测试现已明确隔离默认配置，补测本地编码器、独立缓存及集合选择，没有移除原有断言的覆盖。一次尝试执行云沙箱集成的运行在该组中被停止，未纳入通过统计。最终完整收集显式标记上述外部用例为跳过。
