# 检索与重排

`RetrievalService.search_in_datasets` 从登录身份收窄知识库集合。原语义、关键词和混合策略仍可选。新增 advanced 调用 `research/retrieval.py::advanced_search`，先规整提问，再使用 Weaviate 的向量存储接口和同一集合的 BM25 倒排索引。写入、删除和属性更新沿用已有 Weaviate 数据写入路径。数据库文档和片段状态决定最终可见性。原语义接口实际采用 langchain-weaviate 的搜索实现，底层混合查询参数以安装版本为准。

融合对每条检索路径的重复片段去重，按片段 ID 累加 1/(60+rank)。可设置 `OPENAGENT_CROSS_ENCODER_DIR` 指向本地模型目录。量化 ONNX 输入为问题与候选片段的文本对，输出相关性 logit；另一适配器支持本地 sentence-transformers 模型。默认关闭重排。压缩按句子相关词重叠在 1400 字符预算内抽取，再恢复原句顺序。分词后的真实上下文长度在离线评测中另行测量。

当前 Windows 演示使用 `advanced`，可在工作台报告顶部核对。原版全文路径延迟创建向量检索器，单独使用关键词检索无需连接 Weaviate。固定题集与实际服务对照见 BENCHMARK_REPORT.md。
