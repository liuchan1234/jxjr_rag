# HR 智能问答知识库（RAG）

基于你整理好的问答对数据，做成网页对话式的 HR 制度问答系统，部署在 Railway。

## 技术栈

- **后端**：FastAPI（单服务，不用 LangChain）
- **数据库**：Postgres + pgvector（向量 + 结构化字段一库搞定）
- **Embedding**：bge-m3，走 SiliconFlow API（1024 维）
- **重排**：bge-reranker-v2-m3，走 SiliconFlow API
- **生成**：DeepSeek V3，走你自己的中转站（OpenAI 兼容）
- **前端**：原生 HTML/JS（聊天页 + 管理后台）

## 检索与回答流程

```
用户提问
  └─ ① DeepSeek 改写成独立问题 + 抽取关键词
  └─ ② 并行检索：向量召回 top20  ＋  ILIKE 关键词字面匹配
  └─ ③ 合并去重 → bge-reranker 重排 → 取 top5 组
  └─ ④ 阈值判断：最高分 < RERANK_THRESHOLD → 兜底拒答 + 记入未命中清单
  └─ ⑤ 命中则 DeepSeek 基于标准答流式生成（禁编造）+ 附来源文档
```

## 目录结构

```
app/
  config.py       环境变量
  db.py           连接池 + 建表
  schema.sql      表结构（qa_items / miss_log）
  embeddings.py   bge-m3
  rerank.py       bge-reranker-v2-m3
  llm.py          DeepSeek 改写 + 流式生成
  retrieval.py    检索编排（向量+ILIKE+重排+兜底）
  store.py        管理后台 CRUD + 未命中记录
  sources.py      来源文档整理
  auth.py         两级口令登录
  main.py         FastAPI 入口
ingest/
  clean.py        清洗（GBK转码、多行字段、相似问拆条）
  ingest.py       向量化入库
web/
  login.html  chat.html  admin.html
data/             放源 xlsx/csv
docs/             放源 PDF（供"点开原文"，可后补）
```

## 本地运行

```bash
pip install -r requirements.txt
cp .env.example .env          # 填好各项密钥
python -m ingest.ingest --data data --reset   # 首次导入数据
uvicorn app.main:app --reload
```

打开 http://localhost:8000 ，用 `USER_PASSWORD` 登录聊天页；
管理后台 http://localhost:8000/admin ，用 `ADMIN_PASSWORD` 登录。

## 部署到 Railway

1. **建项目**：Railway 新建 Project，从本仓库 Deploy（或 `railway up`）。
2. **加数据库**：在 Project 里 `+ New → Database → PostgreSQL`。Railway 会自动注入 `DATABASE_URL`，应用启动时会自动建表并启用 pgvector 扩展。
3. **配环境变量**（Service → Variables，照 `.env.example`）：
   - `SILICONFLOW_API_KEY`、`SILICONFLOW_BASE_URL`
   - `DEEPSEEK_API_KEY`、`DEEPSEEK_BASE_URL`（你的中转站）、`DEEPSEEK_MODEL`
   - `USER_PASSWORD`、`ADMIN_PASSWORD`、`SESSION_SECRET`（设一段长随机串）
   - 可选：`RERANK_THRESHOLD`、`VECTOR_TOPK`、`FINAL_TOPK`
   - `DATABASE_URL` 不用手填，Railway 自动给。
4. **启动命令**已在 `Procfile` / `railway.json` 配好：`uvicorn app.main:app --host 0.0.0.0 --port $PORT`。
5. **首次导入数据**：两种方式任选——
   - 命令行：把 xlsx 放进 `data/`，本地连 Railway 的 `DATABASE_URL` 跑
     `python -m ingest.ingest --data data --reset`。
   - 网页：登录管理后台 →「数据导入」标签，直接上传 xlsx/csv，先看校验报告再确认导入
     （支持"追加"与"全量替换"，追加会按标准问自动去重）。
   之后日常维护用管理后台增删改 / 上传补充即可，无需再碰命令行。

## 文档管理（PDF 补全 + 废弃下线）

管理后台「文档管理」标签统一管理每个来源文件：PDF 上传补全、文档启用/废弃。

**文档下线**：每个文档有「停用」和「废弃」两个独立按钮，操作前都会预览受影响的问答，
并区分"仅属于该文件"与"同时引用了其它文件"的条目——只处理前者、后者不动。
- 停用：相关问答从检索排除但保留在库，文档状态变「已停用」，可点「启用」随时恢复。
- 废弃：连同向量永久删除（不可恢复），并一并删除对应 PDF，文档状态变「已废弃」。

**聊天页"点开原 PDF"**：来源文档默认只显示文件名；当 `docs/` 目录里存在同名文件时，
自动变成可点击链接。补全流程：

- 自动扫描全库「来源文档」，列出所有被引用的文件名，并标出 ✓已上传 / ✗缺失。
- **逐行上传**：缺失项旁点「上传」，所选文件会自动按"标准文件名"存盘——你不用手动改名，保证和库里来源名精确对上，链接立即生效。
- **批量上传**：把多个 PDF 拖进拖拽区，系统按文件名自动匹配引用清单并归位，对不上的会列出来让你逐个指定。

### ⚠️ Railway 必须挂持久卷（Volume），否则 PDF 会丢

Railway 容器文件系统是临时的，**每次重新部署都会清空** `docs/`。必须给它挂一个持久卷：

1. 在 web 服务里 → `Settings`/`Volumes` → 新建 Volume。
2. 挂载路径（Mount Path）填成与 `PDF_DIR` 一致的**绝对路径**，例如 `/app/docs`
   （Nixpacks 默认工作目录是 `/app`，`PDF_DIR=docs` 即对应 `/app/docs`）。
3. 之后上传的 PDF 存在卷里，重新部署不再丢失。

（若不想用本地卷，也可改造成接 S3/R2 对象存储，但对本项目规模挂 Volume 最省事。）

## 可调参数

- `RERANK_THRESHOLD`（默认 0.35）：兜底拒答的灵敏度。上线后看实际效果调：
  误拒太多就调低，答错（不该答却答了）太多就调高。
- `SOURCE_SCORE_RATIO`（默认 0.5）：聊天页"来源文档"的显示过滤——只显示重排分
  ≥ 最高分×该比例的来源，滤掉相关度不到一半的"陪跑"候选。**只影响来源显示，
  不影响检索与答案。** 调大（如 0.7）来源更少更精，调小来源更全；永远至少显示
  最相关的那一个。

## 注意事项

- 建库与查询必须用同一个 embedding 模型（bge-m3），不可中途更换，否则向量空间不一致。
- 向量维度固定 1024（bge-m3）；若换模型，需同步改 `schema.sql` 里的 `vector(1024)`。
- pgvector 的 HNSW 索引需要较新版本（Railway 官方 Postgres 已支持）。
