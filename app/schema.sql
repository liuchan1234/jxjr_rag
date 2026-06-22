-- 启用 pgvector 扩展（Railway 托管 Postgres 支持）
CREATE EXTENSION IF NOT EXISTS vector;

-- ============ 问答知识表 ============
-- 设计说明：每一条"问法"（标准问 或 某个相似问）都单独一行、各自一条向量，
-- 但通过 group_id 指向同一组问答，共享同一个标准答与 metadata。
-- 这样召回率更高（任意一种问法都能命中），返回时按 group 去重。
CREATE TABLE IF NOT EXISTS qa_items (
    id           BIGSERIAL PRIMARY KEY,
    group_id     BIGINT NOT NULL,            -- 同一问答组共享
    question     TEXT NOT NULL,              -- 该行对应的问法（标准问或相似问）
    is_primary   BOOLEAN NOT NULL DEFAULT FALSE,  -- 是否为标准问
    answer       TEXT NOT NULL,              -- 标准答
    category     TEXT,                       -- 知识分类
    tags         TEXT,                       -- 知识标签（原始分隔串，便于 ILIKE）
    permission   TEXT DEFAULT '公开',        -- 适用权限
    source_doc   TEXT,                       -- 来源文档（文件名，可能多个）
    version      TEXT,                       -- 版本号
    department   TEXT,                       -- 责任部门
    embedding    vector(1024),              -- bge-m3 向量
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- 向量近邻索引（HNSW，余弦距离）
CREATE INDEX IF NOT EXISTS qa_items_embedding_idx
    ON qa_items USING hnsw (embedding vector_cosine_ops);

-- 常用过滤字段索引
CREATE INDEX IF NOT EXISTS qa_items_group_idx ON qa_items (group_id);
CREATE INDEX IF NOT EXISTS qa_items_category_idx ON qa_items (category);
CREATE INDEX IF NOT EXISTS qa_items_permission_idx ON qa_items (permission);

-- group_id 自增序列（新增问答组时取下一个值）
CREATE SEQUENCE IF NOT EXISTS qa_group_seq;

-- 启用标记：软归档时置为 false，检索时跳过（保留数据可恢复）
ALTER TABLE qa_items ADD COLUMN IF NOT EXISTS active BOOLEAN NOT NULL DEFAULT TRUE;
CREATE INDEX IF NOT EXISTS qa_items_active_idx ON qa_items (active);

-- ============ 文档目录表（来源文件生命周期管理） ============
CREATE TABLE IF NOT EXISTS documents (
    id            BIGSERIAL PRIMARY KEY,
    filename      TEXT UNIQUE NOT NULL,        -- 与 qa_items.source_doc 里提取的文件名一致
    title         TEXT,
    status        TEXT NOT NULL DEFAULT 'active',  -- active / deprecated
    note          TEXT,
    deprecated_at TIMESTAMPTZ,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- ============ 未命中 / 反馈记录表 ============
-- 兜底拒答、低分命中、用户点踩都进这里，供管理后台人工补充
CREATE TABLE IF NOT EXISTS miss_log (
    id           BIGSERIAL PRIMARY KEY,
    question     TEXT NOT NULL,              -- 用户原始问题
    rewritten    TEXT,                       -- 改写后的独立问题
    top_score    REAL,                       -- 当时重排最高分
    status       TEXT NOT NULL DEFAULT 'open',  -- open / resolved / ignored
    reason       TEXT,                       -- miss(兜底拒答) / downvote(点踩)
    answered     TEXT,                       -- 当时给用户的回答（便于复盘）
    count        INT NOT NULL DEFAULT 1,     -- 同一问题被问的次数
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS miss_log_status_idx ON miss_log (status);

-- 解决记录：记下"怎么解决的"，供已解决视图回溯
ALTER TABLE miss_log ADD COLUMN IF NOT EXISTS resolved_at TIMESTAMPTZ;
ALTER TABLE miss_log ADD COLUMN IF NOT EXISTS resolution TEXT;            -- supplement / manual
ALTER TABLE miss_log ADD COLUMN IF NOT EXISTS resolved_group_id BIGINT;  -- 补充答案时关联的问答组
ALTER TABLE miss_log ADD COLUMN IF NOT EXISTS resolution_note TEXT;      -- 答案快照 / 手动备注

-- ============ 提问日志表（用于命中率统计） ============
-- 每一次提问都落一条（无论命中与否），统计看板的数据来源
CREATE TABLE IF NOT EXISTS query_log (
    id           BIGSERIAL PRIMARY KEY,
    question     TEXT NOT NULL,             -- 用户原始问题
    rewritten    TEXT,                      -- 改写后的独立问题
    answerable   BOOLEAN NOT NULL,          -- 是否给出了答案（未触发兜底）
    top_score    REAL,                      -- 重排最高分
    category     TEXT,                      -- 命中（或最接近）条目的分类，用于分类维度分析
    vote         TEXT,                      -- up / down / NULL（用户反馈）
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS query_log_created_idx ON query_log (created_at);
CREATE INDEX IF NOT EXISTS query_log_answerable_idx ON query_log (answerable);
