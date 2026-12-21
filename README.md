# native-go

**知识库 Agent 与 Go 混合检索系统**

用户可以让 Agent 从项目提案、预算批复和供应商报价里找出采购依据，再把结论写成一份可追溯的文档。执行中可以补充约束、暂停任务，或在写入前拒绝操作。

## 一次任务如何完成

1. **规划与执行**　Python Agent 根据任务选择工具，记录计划和执行结果。任务中断后，可以从会话日志恢复，在继续前核对未完成的工具调用。
2. **查找证据**　Go 工作台并行执行向量检索和 BM25 关键词检索，使用 RRF 合并排名，按需精排。返回结果前，服务端会复核权限、文档版本和当前生效的索引。
3. **写入文档**　更新时需提交读到的版本号。如果其他人已经修改文档，工作台会报告冲突。重复调用可依据写入回执核对结果。

## 代码导航

| 目录 | 从哪里开始 |
| --- | --- |
| [agent](agent/) | Python 运行时、FastAPI、SSE、命令行与 React 界面 |
| [agent/native_agent/loop](agent/native_agent/loop/) | 模型调用、工具执行、计划退出和运行预算 |
| [workspace](workspace/) | Go 服务、Vue 工作台、文档版本与异步上传 |
| [workspace/internal/rag](workspace/internal/rag/) | 索引构建、发布、检索和版本复核 |
| [agent/eval](agent/eval/) · [workspace/rag-eval](workspace/rag-eval/) | Agent 业务任务与检索质量评测 |

## 单独运行 Agent

需要 Python 3.10+、uv 和支持 Responses API 的模型服务。会话与记忆模块使用 Unix 文件锁 `fcntl`。请在 Linux 或 macOS 上运行，Windows 用户可使用 WSL。

```bash
cd agent
uv sync
cp -n .env.example .env
```

首次启动前，在本地 `.env` 中填写 `OPENAI_API_KEY`、`OPENAI_BASE_URL` 和 `MODEL_ID`。随附的调试配置会自动批准部分工具调用。建议先在 [运行配置](agent/native-go.toml) 的 `[permission]` 下将 `default_mode` 改为 `"default"`，仅在可信目录中运行。

```bash
uv run python -m native_agent
```

## 接入 Go 工作台

按 [Go 服务启动说明](workspace/README.md) 配置数据库、对象存储、消息队列及检索服务。工作台默认使用 Go 内置运行时。要让 Python Agent 处理新会话，将工作台配置文件里的 `agent.runtime_mode` 设为 `remote`。

对照 [Agent 集成说明](agent/README.md#service) 设置两端匹配的命令、工具和回调凭据，并配置回调地址。在 `agent/` 下启动 Python 服务，再启动工作台。

```bash
uv run python -m native_agent.adapters.web --host 127.0.0.1 --port 8000
```

### 从早期版本升级

两端需同时更新。Python 包名为 `native_agent`，启动配置为 `native-go.toml`。对照 [Go 配置示例](workspace/config.example.yaml) 和 [集成变量表](workspace/README.md) 更新 `native_agent_*` 配置项与 `NATIVE_AGENT_*` 环境变量。工作台环境变量统一使用 `NATIVE_WORKSPACE_*`，包括 `NATIVE_WORKSPACE_CONFIG` 和 `NATIVE_WORKSPACE_RAG_EVALUATION_TOKEN`。旧变量不再生效。登录 Cookie 改名后需要重新登录。

已有部署先停止新写入，等上传和索引队列清空，再停服备份。新安装默认使用 MySQL 库 `native_workspace` 和 MinIO 桶 `native-workspace`。沿用旧数据时，先在配置中指定原 DSN 和桶名。如需迁移桶，请同步迁移对象和数据库中的 `bucket_name`。Qdrant 集合名参与向量空间配置校验，升级前需规划索引重建并验证检索，不能只改集合名。生产者与消费者需同时切换到新队列。

若要沿用已有会话，先停服并备份工作目录，再将原本保存 `sessions/` 和 `memory/` 的隐藏目录整体迁移到 `.native-go/`，不要覆盖已有的新目录。前端不会自动迁移浏览器中的会话列表缓存。工作台入口为 `/agent`。

## 离线验证

在仓库根目录运行以下命令。Python 单测使用模拟模型，建议在未添加本地 `.env` 的干净副本中运行。

```bash
(cd agent && MODEL_ID=test-model OPENAI_API_KEY=test-key OPENAI_BASE_URL=http://127.0.0.1:1/v1 uv run python -m unittest discover -s tests -q)
(cd workspace && go test ./... && go build ./...)
```

提示词回归测试所需的两份 JSON 仅保留 `instructions` 字段。它们由已有的 v2 提示词和版本差异重建，并与历史 SHA-256 摘要核对。仓库未包含真实模型请求记录或完整评测运行目录。

历史评测资料中的项目名称和路径已统一。历史指标和校验值仅对应当时的实验，原始资料可从 Git 历史查阅。复现实验前，请针对当前版本重新生成基线。
