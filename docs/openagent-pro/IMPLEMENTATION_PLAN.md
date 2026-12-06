# 里程碑与验收方式

|里程碑|执行记录|复核入口|
|---|---|---|
|下载包基线|保留上游追踪和原工作树差异|BASELINE.md|
|检索|倒排索引查询、RRF、离线重排与抽取式压缩|ADVANCED_RAG.md|
|规划|有限并行 DAG、验收条件与错误改写|ADAPTIVE_PLANNING.md|
|多角色|结构化分工、反证和两轮审查|MULTI_AGENT.md|
|研究|服务端证据、引文锚定和冲突处理|DEEP_RESEARCH.md|
|记忆|显式偏好和隔离的历史任务结果|HIERARCHICAL_MEMORY.md|
|产品接入|登录工作台、原调试 SSE、来源查看和记忆操作|DEMO_GUIDE.md|
|实验与运行|真实本机小模型、原版对照和本地检索题集|BENCHMARK_REPORT.md、DEPLOYMENT.md|

开发顺序按用户要求将 Docker 安装放在原生可验证内容之后。源码分阶段提交；原始完整外部依赖验收、生产向量库与 DeepSeek 云端验证分别列示。保留真实测量与缺口，以便下一轮复验。
