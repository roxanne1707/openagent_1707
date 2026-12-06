# OpenAgent Pro 本机架构

应用保留 Vue 3、Flask、LangChain、LangGraph、PostgreSQL 和 Redis。工作台是一条只读知识库研究链，调用已有应用配置、模型提供商与检索服务。启用 Deep Thinking 并绑定知识库后，文本比较和调研类问题也可从原调试对话进入。

```mermaid
flowchart TD
  UI[Vue 工作台 / Deep Thinking] --> Auth[Flask 登录与应用所有者校验]
  Auth --> Plan[问题路由与 DAG 校验]
  Plan --> Pool[最多三个并行检索任务]
  Pool --> RAG[RetrievalService 校验所属知识库]
  RAG --> Search[Weaviate dense / BM25 或指定原版全文]
  Search --> Audit[PG 校验可用片段]
  Audit --> Evidence[证据注册与 SHA-256]
  Evidence --> Review[分析与最多两轮审查]
  Review --> Check[陈述与引用校验]
  Check --> Coverage[逐个核对比较对象和指标]
  Coverage -->|缺少来源时仅查该项| RAG
  Coverage -->|有原文时直接补答并验引文| Report[断言 / 引文 / 必答项状态]
  Report --> UI
  Plan <--> Memory[账户与应用隔离的 SQLite 研究记忆]
```

入口在 `api/internal/handler/app_handler.py` 的 `research`、`research_memory` 和 `AppService.debug_chat`。适配层 `internal/service/research_service.py` 把 Flask 上下文传入工作线程；模型、身份和检索权限由服务端决定。核心逻辑在 `api/internal/core/research/`。前端组件为 `ui/src/views/space/apps/components/ResearchWorkbench.vue`。

项目保留原工具调度与 A2A 实现。新研究角色通过同一应用模型的结构化接口协作，研究任务仅使用已绑定知识库。普通聊天、工作流和 MCP 继续使用上游入口。SQLite 数据文件位于 API 的 storage 共享目录，适用于本机单实例；多宿主部署需要迁移至共享数据库。
## 长任务恢复设计评估

普通聊天的 FunctionCallAgent._build_agent 在 function_call_agent.py 中调用 StateGraph.compile()。安装版本的 compile 支持 checkpointer，但研究工作台调用的是 research_service.run_studio → engine.research → planning.run_plan。给聊天图加 saver 无法保存另一个线程池中的 pending、results、failed 和剩余调用次数。本地仅安装 checkpoint 的 base、memory、serde，进程内 saver 无法跨进程恢复。

本轮决定暂缓实现。后续最小变更是在一次已验收子任务写入时，将研究 run_id、账户、应用、图版本、完成/待办节点、证据标识、余量和最新序号一起事务保存。恢复先重新验权并核对知识库、模型和源版本，再用乐观锁领取运行权。已提交的节点复用持久化输出；进程在外部调用成功但尚未落库时退出仍可能重发，需记录调用尝试和幂等键，不能承诺模型调用严格一次。若迁入 LangGraph，应先只迁移研究调度边界，并确认持久化 saver 与当前版本兼容。验收应在三节点任务中强制重启，检查恢复后的来源、预算、并发领取和重复调用。当前不存在可恢复任务 API。
