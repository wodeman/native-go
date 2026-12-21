# native-go · 知识库 Agent 与 Go 混合检索系统

给 Agent 一个目标，它可以查阅资料、比较方案，再把结论写成文档。执行过程中，你能看到它读了什么、准备改什么，也可以补充要求、暂停任务或拒绝写入。

**Python Agent** 负责规划、调用工具和恢复任务。**Go 工作台** 管理文档、检索和写入权限。两者可以独立运行，也可以通过 HTTP 和 SSE 协作。

[运行截图](#运行截图) · [快速启动](#快速启动) · [源码导航](#源码导航) · [评测与验证](#评测与验证)

## Agent 怎样完成一次任务

> 春季发布会选哪个场地？对照预算批复和报价，算出差额，确认后保存采购建议。

下面以 Go 工作台接入 Python Agent、写入需要确认的模式为例。

```text
用户提交目标，选择可用的资料和工具
  │
  ▼
Go 工作台创建任务，绑定用户、工作区和授权范围
  │
  ▼
Python Agent 读取会话，制定计划
  │
  ├─> 查找依据 → 搜索文档、读取原文
  │              └─> 资料不足 → 带着工具结果继续查找
  │
  ├─> 比较方案 → A 节余 1,200 元，B 超出 600 元
  │
  └─> 请求写入 → 用户确认
                  ├─> 拒绝 → 不执行这次写入
                  └─> 允许 → Go 复核权限，更新时检查版本
                              ├─> 版本冲突 → 重新读取，保留他人修改
                              └─> 写入受理 → 保存回执，异步处理文档和索引
```

**工具执行后，结果会回到下一轮模型请求。** 比如，报价里只写了未税价，Agent 还可以继续查找税费条款。执行计划、工具调用和文本通过 SSE 推送到页面，用户可以在中途补一句“只比较含税总价”。

## 运行截图

### 1. Agent 读取材料并执行计划

预算上限是 12,000 元。Agent 读取两份材料后列出差额，获得确认后将建议保存为 Markdown。右侧可以核对三步计划和事件顺序。

![Agent 会话中展示场地比价、文件读写、已完成的三步计划和事件时间线](docs/images/agent-run.png)

<details>
<summary>查看写入前的审批弹窗</summary>

在 `default` 权限模式下，本次 `write_file` 调用会等待用户选择。拒绝后，这次调用不会写入文件。

<img src="docs/images/agent-approval.png" width="620" alt="Agent 等待用户拒绝或允许本次文件写入">

</details>

### 2. 在工作台核对文档版本

打开「市场部资料库 → 春季发布会」，可以在同一目录查看预算、报价和采购建议。编辑器右上角的 **V2** 表示当前打开的是第 2 版。

![Vue 工作台的目录树和第二版采购建议，正文含比价依据和签约前检查项](docs/images/workspace-document.png)

### 3. 从 Go 接口查到 MySQL

接口返回 3 份当前文档，数据库保留了 5 条版本记录。《采购建议》的第 1 版仍然存在，当前版本指向第 2 版。下图只展示接口中的文件名、状态和版本号，SQL 则列出全部版本。

![Go 健康检查、文档列表接口及 MySQL 文档版本联表查询结果](docs/images/api-mysql.png)

> **演示环境**　以上是同一采购场景的两组本地实拍。独立 Agent 使用脚本模拟模型响应，实际执行了计划、文件读写与审批。工作台使用预置示例文档、Go API、MySQL 和兼容 Redis、S3 的本地服务。本次未演示远程模型、异步索引或跨服务写回。

## 三个关键设计

**任务中断后，怎样避免重复写入？** Agent 将运行事实按顺序追加到 JSONL 日志，检查点可以从日志重建。恢复时先核对每次工具调用的结果。若写入已发出却没收到结果，系统会保留不确定状态，避免盲目重试。工作台还会按任务和调用编号保存写入回执，供后续核对。

**文档刚改过，如何避免引用旧内容？** Go 服务为新版本单独构建索引，校验通过后再切换生效版本。检索时，向量召回和 BM25 关键词召回互补，通过 RRF 合并排名，还可启用精排。返回前再用 MySQL 核对权限、文档状态和索引版本。因此，文档更新后到新索引就绪前，可能暂时搜不到这份文档。

**谁能决定 Agent 可以改什么？** 任务启动时，工作台绑定用户身份和工具范围。审批只在授权范围内生效。即使模型传入其他文档编号，Go 服务仍会校验访问范围。更新还要带上读取时的版本号，防止覆盖刚刚发生的修改。

<details>
<summary>展开查看文档从上传到可以搜索的过程</summary>

```text
文件上传 → MinIO 临时区 → MySQL 事务登记任务和 Outbox 事件
                                 │
                                 ▼
                   RabbitMQ 投递 → Worker 领取租约
                                 │
                                 ▼
                 发布文档版本 → 解析、切块、生成向量
                                 │
                                 ▼
                校验新索引 → 原子切换生效版本 → 可检索
```

如果投递失败，后台可以根据 Outbox 重新投递。Worker 崩溃后，其他实例可以接管过期任务。发布前还要核对任务持有者，防止旧 Worker 恢复后覆盖新结果。

</details>

## 快速启动

### 独立运行 Python Agent

只体验文件读写和审批时，可以先启动 Agent。需要 Python 3.10+、uv、Node.js 和兼容 OpenAI Responses API 的模型服务。会话模块使用 Unix 文件锁，Windows 用户请在 WSL 中运行 Python。

在仓库根目录打开第一个终端。

```bash
cd agent
uv sync
cp -n .env.example .env
```

在本地 `.env` 填写 `OPENAI_API_KEY`、`OPENAI_BASE_URL` 和 `MODEL_ID`。仓库自带的[调试配置](agent/native-go.toml)使用 `auto_approve`。下面给演示目录单独生成一份需要确认的配置，不改仓库文件。

```bash
DEMO_DIR="$(mktemp -d)"
sed 's/default_mode = "auto_approve"/default_mode = "default"/' native-go.toml > "$DEMO_DIR/native-go.toml"
printf '%s\n' '场地含税预算上限为 12,000 元。' > "$DEMO_DIR/预算批复.md"
printf '%s\n' 'A 场地含税 10,800 元，B 场地含税 12,600 元。' > "$DEMO_DIR/场地报价.md"
uv run python -m native_agent.adapters.web --host 127.0.0.1 --port 8000 \
  --workdir "$DEMO_DIR" --config "$DEMO_DIR/native-go.toml"
```

在仓库根目录打开第二个终端，启动 React 界面。

```bash
cd agent/frontend
npm ci
npm run dev -- --port 5173 --strictPort
```

打开 [Agent 界面](http://127.0.0.1:5173)，输入「读取预算批复和场地报价，比较含税价格，确认后将建议写入采购建议.md」。实际计划和回答随模型变化。独立服务只应在可信目录和本地网络中运行，工作目录不提供操作系统级隔离。

### 接入 Go 工作台

工作台默认用 Go 内置运行时处理新会话。要使用上面的 Python Agent，在 `workspace/config.yaml` 中将 `agent.runtime_mode` 设为 `remote`。

1. 按[工作台启动说明](workspace/README.md#本地启动)准备 MySQL、Redis、MinIO、RabbitMQ 和 Qdrant，初始化数据库，复制并填写[配置示例](workspace/config.example.yaml)。
2. 对照 [Agent 集成配置](agent/README.md#service) 和 [Go 配置表](workspace/README.md#本地启动)，分别设置命令、工具及回调的共享凭据，填写生命周期和审批回调地址。配置后重启 Python 服务。
3. 在仓库根目录分别打开两个终端，启动 Go 服务和 Vue 工作台。

```bash
# 终端一
cd workspace
go run ./cmd/server

# 终端二
cd workspace/frontend
npm ci
npm run dev -- --host 127.0.0.1 --port 5174 --strictPort
```

检查 [Go 健康接口](http://127.0.0.1:8098/healthz)，再打开 [工作台](http://127.0.0.1:5174)。工作台会话由 Go 服务创建，独立 Agent 的本地会话不会自动获得工作台的文档权限。

## 源码导航

| 想了解的问题 | 从这里读起 |
| --- | --- |
| 模型何时继续调用工具，何时结束任务？ | [执行循环](agent/native_agent/loop/agent_loop.py) · [单轮决策](agent/native_agent/loop/agent_turn.py) |
| 哪些工具需要审批，哪些可以并行？ | [权限判断](agent/native_agent/tool/tool_permission_pipeline.py) · [工具调度](agent/native_agent/tool/tool_scheduler.py) |
| 长对话如何压缩，中断后怎样恢复？ | [上下文压缩](agent/native_agent/context/context_compaction.py) · [会话恢复](agent/native_agent/session/session_restore.py) · [调用恢复](agent/native_agent/session/tool_call_recovery.py) |
| 工作台如何调用 Python Agent？ | [Go 任务管理](workspace/internal/agent/runs.go) · [Python 集成适配器](agent/native_agent/integration/runtime_adapter.py) |
| 文档怎样发布新版本，旧切片如何被过滤？ | [上传](workspace/internal/workspace/uploads.go) · [索引发布](workspace/internal/rag/service.go) · [检索复核](workspace/internal/rag/retrieval_authority.go) |

## 评测与验证

[Agent 业务评测](agent/eval/benchmark_v1/)关注任务是否完成、操作是否越权、结果能否验证。[检索评测](workspace/rag-eval/)单独检查目标文档有没有进入候选集，以及证据最终排在第几位。这样可以区分“没有搜到”和“搜到了但排名靠后”。

在仓库根目录运行以下检查。Python 单测使用模拟模型，请使用未添加本地 `.env` 的干净副本。

```bash
(cd agent && MODEL_ID=test-model OPENAI_API_KEY=test-key OPENAI_BASE_URL=http://127.0.0.1:1/v1 uv run python -m unittest discover -s tests -q)
(cd agent/frontend && npm ci && npm test && npm run lint && npm run build)
(cd workspace && go test ./... && go build ./...)
```

仓库只保留了部分评测材料。提示词回归测试使用重建并核对过摘要的 `instructions`，真实模型请求和完整运行目录未随仓库发布。历史指标对应各自的实验版本，复现前需重新生成基线。

<details>
<summary>从早期版本升级</summary>

两端需同时更新。Python 包名为 `native_agent`，启动配置为 `native-go.toml`。对照 [Go 配置示例](workspace/config.example.yaml) 和 [集成变量表](workspace/README.md) 更新 `native_agent_*` 配置项与 `NATIVE_AGENT_*` 环境变量。工作台环境变量统一使用 `NATIVE_WORKSPACE_*`，包括 `NATIVE_WORKSPACE_CONFIG` 和 `NATIVE_WORKSPACE_RAG_EVALUATION_TOKEN`。旧变量不再生效。登录 Cookie 改名后需要重新登录。

已有部署先停止新写入，等上传和索引队列清空，再停服备份。新安装默认使用 MySQL 库 `native_workspace` 和 MinIO 桶 `native-workspace`。沿用旧数据时，先在配置中指定原 DSN 和桶名。如需迁移桶，请同步迁移对象和数据库中的 `bucket_name`。Qdrant 集合名参与向量空间配置校验，升级前需规划索引重建并验证检索，不能只改集合名。生产者与消费者需同时切换到新队列。

若要沿用已有会话，先停服并备份工作目录，再将原本保存 `sessions/` 和 `memory/` 的隐藏目录整体迁移到 `.native-go/`，不要覆盖已有的新目录。前端不会自动迁移浏览器中的会话列表缓存。工作台入口为 `/agent`。

</details>
