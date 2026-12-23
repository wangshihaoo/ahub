# AHub · 本地智能体工作台

AHub 是一个基于 **FastAPI + OpenAI Python SDK** 的本地 ChatGPT 风格智能体工作台。主对话可使用 OpenAI 兼容接口暴露的全部模型；知识库默认开启，数据面完全使用本地 **PostgreSQL / Redis(Celery) / Milvus / Neo4j / MinIO**，知识库 LLM、Embedding 与 Rerank 使用阿里云百炼。

![stack](https://img.shields.io/badge/Backend-FastAPI-009688) ![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB) ![License](https://img.shields.io/badge/Usage-Local%20Workspace-0d9488)

## 1. 已实现能力

| 能力 | 状态 | 实现位置 / 说明 |
|---|---|---|
| OpenAI SDK 对话与流式输出 | ✅ | `AsyncOpenAI.chat.completions.create(stream=True)`，SSE 转发 delta / reasoning / usage |
| 模型选择菜单列出当前 Key 全部模型 | ✅ | `GET /api/models` 动态读取 `client.models.list()`，前端不写死模型清单 |
| 思考过程展示、停止生成 | ✅ | `reasoning_content` / `reasoning` 增量；AbortController 中止并持久化已生成内容 |
| 重新生成、编辑后重发 | ✅ | `regenerate` / `messages/{id}/edit`，更新后的用户消息重新进入上下文 |
| 对话历史、搜索、重命名、归档、删除、导出 | ✅ | PostgreSQL 持久化；支持 Markdown / JSON 导出 |
| 项目空间与项目指令 | ✅ | `projects` 表；对话归属项目，项目背景与要求自动进入系统提示词 |
| 全局自定义指令、用户画像、长期记忆 | ✅ | `user_preferences` / `memories` 表；助手也可通过 `save_memory` 工具记住明确偏好 |
| 工具调用 | ✅ | 计算器、当前时间、单位换算、DuckDuckGo 网页搜索、公开网页读取、本地知识库检索、长期记忆 |
| 多轮工具循环（Agent Loop） | ✅ | 最多 `MAX_TOOL_ROUNDS=6` 轮，工具异常回传给模型恢复；不支持 tools 的模型自动降级普通对话 |
| 多模态/推理模型兼容 | ✅ | 按 400 错误自适应 `stream_options`、`max_tokens → max_completion_tokens`、去除不支持的 temperature |
| 本地知识库默认开启 | ✅ | `ENABLE_LOCAL_KB_DEFAULT=true`；新对话默认注入检索上下文并显示引用 |
| 原始文件存储 | ✅ | MinIO，对象键 `<kb>/<document_id>/<filename>`，保留下载与重索引能力 |
| 文档解析与切片 | ✅ | TXT/MD/JSON/CSV/日志/代码/YAML/HTML/XML/PDF/DOCX；重叠窗口切片 |
| 向量库 | ✅ | Milvus Standalone 集合 `MILVUS_COLLECTION_NAME`，每切片包含内容、向量、文档/切片定位、哈希等字段 |
| 知识图谱 | ✅ | Neo4j 存储 `Entity`、`Chunk`、`RELATED`、`MENTIONED_IN`；关系带 `document_id` / `chunk_id` 溯源 |
| 异步任务 | ✅ | Celery worker 消费 Redis broker；任务结果存 Redis result backend；文档进度/阶段写回 PostgreSQL |
| 健康检查与降级 | ✅ | `/api/health` 检查 PostgreSQL/Redis/Milvus/Neo4j/MinIO；未填 Key 时界面明确提示且不崩溃 |
| 全部新增接口异常处理 | ✅ | 领域错误 `AppServiceError` + 全局兜底 + 数据库/外设显式异常转换 |

### 1.1 前端入口

浏览器访问 `http://127.0.0.1:8000/`。界面包含：

- 左侧对话历史、项目选择、新建项目、搜索、重命名、归档、删除；
- 中央流式消息区：Markdown、代码块复制、引用来源、工具运行迹、可折叠思考过程、重新生成、编辑、复制；
- 输入区：模型下拉菜单（全部可用模型）、重新拉取模型、本地知识库开关、工具开关、上传文件；
- 本地知识库抽屉：五项服务状态、文档/切片/实体/关系统计、拖拽上传、进度、下载、重新索引、删除、带 Rerank 的检索测试；
- 对话设置：系统提示词、温度、全局自定义指令、当前项目指令、记忆开关、长期记忆增删、导出 Markdown。

## 2. 架构与数据归属

```text
Browser (vanilla ES Modules, frontend/)
   │ REST + SSE
FastAPI (app/main.py, app/api/*)
   ├── OpenAI SDK ─────────────► 主对话 / 推理 / 工具调用（OPENAI_API_KEY）
   ├── SQLAlchemy + psycopg ───► PostgreSQL：会话、消息、项目、记忆、偏好、知识库、文档元数据、切片元数据
   ├── MinIO SDK ──────────────► 原始文件字节
   ├── Celery.apply_async ─────► Redis broker(db 0) ─► Celery worker(queue=agent_rag)
   │                                  │
   │                                  ├─► MinIO 下载原文 → 解析/切片
   │                                  ├─► 百炼 Embedding → Milvus 写入全部切片与向量
   │                                  ├─► 百炼 LLM 抽取实体关系 → Neo4j 写入图谱与切片溯源
   │                                  └─► Redis result backend(db 1) 保存任务状态
   ├── Milvus ─────────────────► 文档切片正文 + Embedding 向量（按 knowledge_base_id 过滤）
   ├── Neo4j ──────────────────► Entity / Chunk / RELATED / MENTIONED_IN
   └── 百炼兼容接口 ───────────► 知识库 LLM(qwen-plus) / Embedding(text-embedding-v4) / Rerank(gte-rerank-v2)
```

### 2.1 Milvus 切片字段

`chunk_id`(PK)、`document_id`、`knowledge_base_id`、`filename`、`chunk_index`、`content`、`embedding`(FLOAT_VECTOR)、`page_start`、`page_end`、`token_estimate`、`content_hash`。集合不存在时自动创建并建 `AUTOINDEX/COSINE`；集合存在时校验字段与向量维度，配置不一致会返回明确错误而非静默写坏数据。

### 2.2 Neo4j 图模型

- `(:Entity {id, name, normalized_name, type, description, knowledge_base_id})`
- `(:Chunk {chunk_id, document_id, knowledge_base_id, filename, chunk_index, page_start, page_end, preview})`
- `(:Entity)-[:MENTIONED_IN {confidence}]->(:Chunk)`
- `(:Entity)-[:RELATED {type, chunk_id, document_id, description, confidence}]->(:Entity)`

同一实体按知识库 + 规范化名称 + 类型生成稳定 ID；同一实体在多个切片出现会产生多条 `MENTIONED_IN`，关系以切片为单位保存，因此可以回溯到原文切片。删除文档会同步删除该文档的 Chunk、关系及失去全部提及的孤儿实体。

## 3. 基于 REA 的 ChatGPT 桌面 WebView 分析

分析目标为本机已安装的 ChatGPT 桌面应用 `OpenAI.Codex_26.1215.5372.0_x64__2p2nqsd0c76g0` 的 `resources/webview.asar`（SHA-256 `6e35aefc...d4576f9e2fd89db09`），以及从官方 ASAR 解出的只读前端资源。**第三方解包资源仅保存在本地 `reverse-engineering/`，已被 `.gitignore` 排除，不随仓库分发。**

### 3.1 REA 取证记录（observed）

| 取证 | 结论 |
|---|---|
| `inspect_electron_fuses`、`inspect_artifact`、`extract_artifact`（Evidence `ev_0a27...`、`ev_4a03...`、`ev_c7fc...`） | 确认为 Electron 应用；`webview.asar` 清单 15,449 节点 / 15,531 occurrence；提取了入口 HTML 等文件用于后续静态分析 |
| `analyze_javascript_application`（summary `ev_13ae0296...`，parent `ev_0d6f5336...`） | 对 5 个关键业务 bundle 做 AST/语义静态分析：5 个文件全部解析成功，共 62,956 AST 节点、189,842 字节；识别出 storage、module、network candidate 等事实 |
| `javascript-facts`（`ev_39caa4e8...`） | 在模型输出相关 bundle 中观测/推断出 `temporary-chat`、`training_disabled`、`enable_customization_controls`、`show_share_button` 等开关；其中多项标识为低置信网络候选，不等同于服务端已启用 |
| `trace_application_feature`（`ev_b56dea28...`，trace `jatr_1d1406a2...`） | `temporary-chat` 命中 1 个种子节点，9 个节点、8 条边、3 条终止路径；证明客户端存在临时会话参数处理路径 |
| 产品层静态字符串统计（补充 triage，非 REA 语义结论） | 官方 9,639 个异步 JS bundle 中出现了临时会话、自定义指令、记忆、项目、归档/重命名、附件、多轮工具、分享/导出、推理强度等客户端实现标识 |
| 传输层 bundle 静态核对（`898560.b1630da9b8.js`） | 出现 `send: "/f/conversation"`、`resume: "/f/conversation/resume"`、`stop: "/stop_conversation"`，以及 `response`/`stop`/`stop_accepted` 事件和 SSE 转接逻辑；来自源码字面量核对 |

### 3.2 从观察到复现的映射

| 观察到的模式 | AHub 中的本地等价实现 |
|---|---|
| 会话发送 + 长连接流式事件 + 停止（`/f/conversation`、`/stop_conversation`） | `POST /api/chat` SSE；客户端 AbortController 中止；后端捕获取消并落库 `stopped` |
| 消息分支/编辑重写、重新生成 variants | 用户消息编辑后删除其后消息并重发；`POST /api/conversations/{id}/regenerate` |
| 临时会话/训练禁用开关 | 本地不依赖云端账户：所有数据只存本机；未实现云端临时会话的认证态语义 |
| 自定义指令、记忆、项目 | `user_preferences`、`memories`、`projects` 三组 PostgreSQL 表；注入系统提示词；`save_memory` 工具 |
| 会话管理（归档、重命名、附件、导出） | 归档/重命名/删除 API + UI；附件上传进入本地知识库；Markdown/JSON 导出接口 |
| 推理强度与思考内容 | 透传/展示 OpenAI 兼容接口返回的 `reasoning_content` 或 `reasoning`；兼容推理模型字段差异 |
| 分享/导出、定制化控件 | 本地导出 Markdown/JSON、项目/指令/记忆定制；不模拟云端公开分享链接 |

### 3.3 分析边界与未复现部分

- REA 对 9.8 MB 的聚合 bundle `749749...` 在 1,024 MiB V8 old-space 下触发资源上限（`ev_2adcdbea...`），未将其语义图当作完整证据；对其只做了字面量定位并由更小的 `898560...` 传输 bundle 交叉验证。
- 静态分析只能证明客户端存在代码路径，不证明服务端启用、账户有权限或运行时会触发。完整验证仍需运行时抓包/登录态，这不是本次本地无凭证复现的前提。
- **需要第三方账号/OAuth/云端服务或付费能力的功能不纳入复现**：账号登录与云同步、支付/订阅、GPTs 商店、第三方 Connectors/MCP 市场、云端 Codex/Automations、DALL·E/图像生成、Realtime 语音、Plaid/金融数据、带身份校验的分享与协作。
- **本版未提供的能力**：浏览器自动化操控、任意 Python 代码执行沙箱、完整 Deep Research 递归研究代理、视觉图像理解（上传仅做文本文档 RAG）。这些不是“缺 Key 就失败”的占位功能；相应界面不会伪装成已实现。多步联网检索由 `web_search + fetch_url + 工具循环` 完成，属于可核查的降级等价能力。
- 这是**行为级、协议层和产品能力的独立本地复现**，不包含、不调用也不绕过 ChatGPT 私有接口鉴权；没有复制其专有后端代码或把 ChatGPT 登录凭证写入项目。

## 4. 配置

复制 `.env.example` 为 `.env`。项目只从环境变量/`.env` 读取密钥，源码中没有硬编码 API Key。

```dotenv
# 主对话 OpenAI SDK
OPENAI_API_KEY=                 # 先留空，手动补齐
OPENAI_BASE_URL=https://api.openai.com/v1
OPENAI_DEFAULT_MODEL=           # 可留空：自动用当前 Key 返回的第一个模型

# 阿里云百炼（知识库专用）
DASHSCOPE_API_KEY=              # 先留空，手动补齐
BAILIAN_BASE_URL=https://dashscope.aliyuncs.com/compatible-mode/v1
BAILIAN_LLM_MODEL=qwen-plus
BAILIAN_EMBEDDING_MODEL=text-embedding-v4
BAILIAN_EMBEDDING_DIMENSIONS=1024
BAILIAN_RERANK_MODEL=gte-rerank-v2

# 本地知识库
ENABLE_LOCAL_KB_DEFAULT=true
MILVUS_VECTOR_DIM=1024          # 必须与 BAILIAN_EMBEDDING_DIMENSIONS 一致
CHUNK_SIZE=1000
CHUNK_OVERLAP=150
RAG_TOP_K=8
RAG_RERANK_TOP_N=5
```

- 修改 `.env` 后重启 FastAPI 与 Celery worker。
- `OPENAI_BASE_URL` 可替换为任意 OpenAI 兼容网关；模型菜单读取该网关 `/models` 返回的全部 id。部分非聊天模型（例如 embedding 模型）也会出现在列表中，选择后由上游决定是否可用于 `/chat/completions`。
- `DASHSCOPE_API_KEY` 空时，应用启动、会话与基本管理正常；上传文档将进入失败状态并给出 `DASHSCOPE_API_KEY 尚未配置` 原因，不会伪造索引成功。
- `MAX_UPLOAD_BYTES` 默认 25 MiB；`CORS_ORIGINS` 可按部署调整。

## 5. 启动本地基础设施

> 本机已有以下已启动服务时可直接复用，无需重复 `compose up`：PostgreSQL (`127.0.0.1:55462`，容器 `ahub-postgres`)、Redis (`127.0.0.1:6379`，容器 `ragp-redis`)、MinIO (`127.0.0.1:9000`，容器 `minio`)、Milvus (`127.0.0.1:19530`，容器 `milvus-standalone`)、Neo4j (`127.0.0.1:7687`，容器 `neo4j`)。

干净环境可用仓库内 `docker-compose.yml`（在 WSL/Docker Engine 中运行）：

```bash
cd /home/wsh/MY_PROJECT/Agent_ui
# 先确保 .env 中 POSTGRES_PASSWORD / MINIO_ACCESS_KEY / MINIO_SECRET_KEY / NEO4J_PASSWORD 已填
docker compose config --quiet
docker compose up -d
docker compose ps
```

服务与端口：

| 服务 | 端口 | 用途 |
|---|---|---|
| PostgreSQL 17 | `55462` → 5432 | 全部结构化数据 |
| Redis 7 | `6379` | DB0 Celery broker；DB1 Celery result；DB2 可选应用缓存 |
| MinIO | `9000` API / `9001` Console | 用户原始文件 `MINIO_BUCKET_NAME` |
| Milvus Standalone v3.0.7 | `19530` / `9091` | 切片正文与向量；内嵌 etcd 配置位于 `deploy/milvus/embedEtcd.yaml` |
| Neo4j 2026.11 | `7687` Bolt / `7474` HTTP | 实体、关系、切片溯源 |

说明：`docker-compose.yml` 的卷与当前开发机上既有容器使用的卷名不同；如果端口已被占用，请停止旧容器或删除 compose 中冲突的端口映射。生产环境不要沿用示例密码。

## 6. 运行

```bash
cd /home/wsh/MY_PROJECT/Agent_ui
uv sync --group dev                 # 已配置清华 PyPI 源

# 终端 1：FastAPI
uv run uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload

# 终端 2：Celery worker（队列由 .env 的 CELERY_QUEUE 决定，当前为 agent_rag）
uv run celery -A app.tasks.celery_app:celery_app worker \
  -Q agent_rag --loglevel=INFO --pool=solo
```

打开 <http://127.0.0.1:8000/>。

首次启动 FastAPI 会自动建表：`knowledge_bases`、`conversations`、`messages`、`documents`、`document_chunks`、`projects`、`memories`、`user_preferences`，并创建默认知识库 `default`。启动时会对旧库补 `conversations.project_id` 列与索引，不删除已有数据。

### 6.1 应用停止与重启脚本

项目提供两个可执行脚本（位于 `my_script/`），由 WSL/Linux 下的 Bash 运行：

```bash
# 停止 FastAPI 与 Celery worker（幂等；重复执行不会报错）
./my_script/stop.sh

# 重启 FastAPI 与 Celery worker（先调用 stop.sh，再后台启动并等待 /api/config 就绪，最长 60 秒）
./my_script/restart.sh
```

- 管理范围仅为本项目的 **FastAPI (uvicorn)** 与 **Celery worker**；不会停止 PostgreSQL、Redis、Milvus、Neo4j、MinIO，避免影响共享基础设施或其他项目。
- `restart.sh` 使用 `.venv/bin/uvicorn`、`.venv/bin/celery`，从 `.env` 读取 `APP_HOST`、`APP_PORT`、`CELERY_QUEUE` 与 `LOG_LEVEL`。
- 就绪探针只请求轻量的 `/api/config`，不依赖 `/api/health` 的深度外部服务检查；Milvus/Neo4j 等基础设施短暂不可用时应用仍能完成重启，页面会显示 degraded 状态及具体故障组件。重启结束后会额外尝试一次最长 5 秒的 `/api/health` 检查并给出提示，但不会因基础设施降级而误杀已经就绪的 API 进程。
- `restart.sh` 启动前默认清理从交互式 shell 继承的 `HTTP_PROXY` / `HTTPS_PROXY` / `ALL_PROXY`（含小写）。WSL 中若 shell 导出了不可达的本地代理（如 `http://127.0.0.1:15732`），不仅脚本自己的就绪探测会卡住，uvicorn 继承该代理后访问 DeepSeek / DashScope 也会超时。确需经有效代理访问外网时可显式保留：`AHUB_KEEP_PROXY=1 ./my_script/restart.sh`；本地探针始终使用 `curl --noproxy '*'`。
- PID 文件与追加日志写入项目 `logs/`（已被 `.gitignore` 忽略）：`ahub-api.pid`、`ahub-celery.pid`、`ahub-api.log`、`ahub-celery.log`。
- `stop.sh` 先发送 SIGTERM 并等待最多 10 秒；超时才发送 SIGKILL。停止前会校验 `/proc/<pid>/cwd` 与命令行，避免误杀 PID 复用后的其他进程，并兼容此前 `/tmp/ahub-*.pid` 启动方式的进程。
- 在 Windows 终端中调用示例：`wsl.exe -d Ubuntu-22.04 -- bash /home/wsh/MY_PROJECT/Agent_ui/my_script/restart.sh`。

## 7. 主要接口

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/config`、`/api/health` | 安全运行配置与五服务健康状态 |
| GET | `/api/models` | 当前 `OPENAI_API_KEY` 可用模型全量列表；未配置返回 503 `not_configured` |
| GET/POST/PATCH/DELETE | `/api/conversations...` | 历史/搜索/项目过滤、新建、更新、归档、删除、Markdown/JSON 导出 |
| POST | `/api/chat` | SSE 对话；请求体 `conversation_id/message/model/system_prompt/temperature/use_knowledge_base/enable_tools/knowledge_base_id/max_tokens` |
| POST | `/api/conversations/{id}/regenerate` | 重新生成最后一条助手回复 |
| POST | `/api/conversations/{id}/messages/{message_id}/edit` | 编辑用户消息并重发 |
| GET/POST/PATCH/DELETE | `/api/projects`、`/api/memories`、`/api/workspace/preferences` | 项目、长期记忆、全局指令与用户画像 |
| GET | `/api/tools` | 无凭证工具清单（工具执行经模型 function calling） |
| POST/GET | `/api/knowledge/documents` | 上传/列出文档；上传后异步入队解析 |
| GET | `/api/knowledge/documents/{id}/download` | 下载 MinIO 中原始文件 |
| POST | `/api/knowledge/documents/{id}/reindex` | 重新入队解析 |
| DELETE | `/api/knowledge/documents/{id}` | 同步清理 MinIO、Milvus、Neo4j 与 PostgreSQL |
| GET | `/api/knowledge/stats`、`/api/knowledge/entities` | 文档/切片/实体/关系统计与图谱实体检索 |
| POST | `/api/knowledge/query` | 百炼 Embedding → Milvus 检索 → 百炼 Rerank → 相关切片 |
| GET | `/api/tasks/{task_id}` | 从 Redis result backend 读取 Celery 任务状态 |

SSE 事件：`start`、`model`、`delta`、`reasoning`、`citations`、`kb_status`、`kb_warning`、`tool_status`、`tool_result`、`usage`、`done`、`error`。每条事件为 `data: {JSON}\n\n`。

## 8. 测试

```bash
# 单元 + API 测试（临时 SQLite，模拟外部 SDK，不消耗任何模型额度）
uv run pytest -q -m "not infra"

# 真实五组件集成测试（用确定性假百炼响应，真实 PostgreSQL/Redis/Milvus/Neo4j/MinIO）
RUN_INFRA_TESTS=1 CELERY_TASK_ALWAYS_EAGER=true \
  uv run pytest -q tests/test_infra_integration.py -s
```

集成测试覆盖：上传文本 → MinIO 保存原始字节 → eager Celery 任务解析切片 → 假 Embedding 写入真实 Milvus → 假图谱抽取写入真实 Neo4j → PostgreSQL 元数据核对 → RAG 检索命中 → 删除时四个存储与 PostgreSQL 同步清理；同时验证 Redis broker / result backend 可读写与 Celery 连接。

**为什么集成测试用假百炼响应？** `.env` 中 `DASHSCOPE_API_KEY` 按要求留空，CI 不应依赖外部付费模型；因此用同维度的确定性向量和固定实体结果验证本地存储链路。真实语义质量需要填入有效的百炼 Key 后再上传文档验证。

## 9. 运维与安全

- 本应用是**单用户本地工作台，没有登录鉴权**。不要直接把 `APP_HOST=0.0.0.0` 的服务暴露到不可信网络；优先改 `APP_HOST=127.0.0.1` 或置于带认证的反向代理后。
- `.env`、Virtualenv、`reverse-engineering/` 均在 `.gitignore`；不得提交密钥、聊天数据或第三方解包代码。
- `fetch_url` 拒绝 localhost、私网、链路本地、组播和保留地址并在每次重定向前复检；`calculator` 使用 AST 白名单而非 `eval`。
- 向量维度检查：`BAILIAN_EMBEDDING_DIMENSIONS == MILVUS_VECTOR_DIM`；集合维度不符时接口返回 `milvus_dimension_mismatch`，不会写入错误维度。
- 删除文档时若某个外部存储暂不可用，接口在 `warnings` 中返回具体失败项并保留可诊断信息；恢复服务后应重新执行删除/重索引。
- 当前非 Linux `sudo` 未使用；Docker 命令均在 WSL 内以普通用户身份执行。
