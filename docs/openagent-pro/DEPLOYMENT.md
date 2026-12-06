# 本机部署

本机登录入口 http://127.0.0.1:3000/home?login=1 。本地演示账号和随机密码保存在 api/tmp/pro-demo.json，勿提交或分享。API 在 5001，本机 llama.cpp 在 8091。数据库和 Redis 仅监听回环。已执行真实迁移并验证密码登录、创建草稿、工作台、Celery 收发任务及 Workflow SSE。

在 Windows 上进入仓库根目录后运行以下命令恢复原生演示。脚本复用已安装的项目依赖与数据库目录。
```powershell
.\scripts\start-local.ps1
```

本机使用原生 API、UI、数据库、Redis、llama.cpp，配合运行在 Docker 中的 Weaviate 1.39.13。Docker Hub 握手超时后，从 Weaviate 官方 GitHub Release 获取 Linux amd64 包，按发行元数据核验 SHA-256（fbf34125120084e717bdd062b744407eb190a765b52889c2a64cfa677c0af3d4），导入本机镜像 openagent-local/weaviate:1.39.13。容器仅发布回环 HTTP 和 gRPC 端口。独立命名卷 docker_openagent_vectors 避开了 E 盘触发的只读阈值。启动 Docker Desktop 后，可在项目根目录恢复服务：

```powershell
docker compose -f docker/docker-compose.yaml up -d --pull never llmops-weaviate
.\scripts\start-local.ps1
```

本机 api/.env 选择 advanced、本地 MiniLM 嵌入和交叉编码器，使用独立集合 DatasetMiniLM。两份合成手册分别通过向量、BM25 和高级检索的片段 ID 断言。需要重建演示向量时，在 api 目录执行 `.\.venv\Scripts\python.exe -m scripts.pro_demo_vectors`。保留 api/tmp/native、api/.env、docker/.env 及 Docker 数据卷。

早期真实 HTTP 请求在单角色、多角色中均漏答 Core 的 7 天，记录在 benchmark/results/local-research-advanced.json。本轮重载 API 后，以两种模式各执行两道比较题，四个报告都准确引用了两个对象的数值。最新记录在 benchmark/results/final-experiments.json。此验收覆盖合成资料的本地研究链路，公网 COS 上传、云模型与全容器栈仍需分别验证。

普通调试聊天实测返回 5 并结束；真实 HTTP Deep Thinking 复验得到 deep_thinking → deep_step → deep_step → agent_message → agent_end。早一轮连续请求出现过 450 秒读取超时，单次独立请求与 Flask 测试客户端复验均完成。持续并发与长会话尚未压测。MCP 已在单独草稿中保存和读回 stdio 工具绑定，当前上游运行时跳过 stdio 工具执行。

首页聊天使用独立助手 ID 和模型配置。此机在 api/.env 中启用了 OPENAGENT_LOCAL_ASSISTANT=true，使首页对话、介绍和该助手的建议追问使用本地 Qwen。ASSISTANT_AGENT_ID 留空时使用项目默认 UUID。修改这两个设置后重载 API。浏览器实测从 /home 发送“你好”得到 agent_message 与 agent_end，刷新后可读取已保存的答案。
