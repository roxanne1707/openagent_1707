# Windows 下载包基线

开发分支 codex/openagent-pro，以 upstream/main 的 c714c9d5 为参照。上游包含 Windows 不可检出的 Zone.Identifier 路径，下载包有 25 个 skill 文件与上游不同，保留用户工作树。

DeepThinkingAgent._build_agent 已实现 LangGraph 和 DeepAgents 路由，AgentThought/DeepTimelineMiddleware 已向前端发送执行事件。RetrievalService.search_in_datasets 先筛账号所属知识库，再调用 SemanticRetriever / FullTextRetriever / EnsembleRetriever。全文排序使用关键词命中频次。已有 TokenBufferMemory、ConversationService.summary、长期记忆召回与工作流，均属上游功能。

原始 Compose 配置测试：python -X utf8 -m pytest -o addopts= -q api/test/internal/server/test_docker_compose_env.py 在宿主环境得到 5 passed。Docker 延后。原始服务的 LLM、Weaviate、注册、Celery 和 SSE 端到端结果尚未验证。


已完成同机对照。在 59b2d0d 导出的原始源码上，非集成后端套件 2757 passed、11 failed、3 errors、4 skipped、20 deselected。改造版增加工作台路由和原工作流回归测试后，2759 passed，失败与错误的测试名相同。包括 Windows 无 time.tzset、Unix 路径和启动脚本假设、沙箱模板默认值、测试数据库夹具等。后续会话适配专项套件 90 passed。原版和改造版前端全量分别 1006 passed。生产构建完成，有既有分包体积警告。
