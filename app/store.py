"""管理后台与未命中记录的数据库操作。"""
from . import embeddings
from .db import get_pool, vec_literal


# ---------------- 问答组 CRUD ----------------

def list_groups(search: str = "", limit: int = 200) -> list[dict]:
    sql = """
        SELECT group_id,
               array_agg(question ORDER BY is_primary DESC, id) AS questions,
               max(answer)      AS answer,
               max(category)    AS category,
               max(tags)        AS tags,
               max(permission)  AS permission,
               max(source_doc)  AS source_doc,
               max(version)     AS version,
               max(department)  AS department
        FROM qa_items
    """
    params: list = []
    if search:
        sql += " WHERE question ILIKE %s OR answer ILIKE %s OR category ILIKE %s "
        params += [f"%{search}%", f"%{search}%", f"%{search}%"]
    sql += " GROUP BY group_id ORDER BY group_id DESC LIMIT %s"
    params.append(limit)
    with get_pool().connection() as conn:
        rows = conn.execute(sql, params).fetchall()
    keys = ["group_id", "questions", "answer", "category", "tags",
            "permission", "source_doc", "version", "department"]
    return [dict(zip(keys, r)) for r in rows]


def get_group(group_id: int) -> dict | None:
    sql = """
        SELECT group_id,
               array_agg(question ORDER BY is_primary DESC, id) AS questions,
               max(answer) AS answer, max(category) AS category, max(tags) AS tags,
               max(permission) AS permission, max(source_doc) AS source_doc,
               max(version) AS version, max(department) AS department
        FROM qa_items WHERE group_id = %s GROUP BY group_id
    """
    with get_pool().connection() as conn:
        row = conn.execute(sql, (group_id,)).fetchone()
    if not row:
        return None
    keys = ["group_id", "questions", "answer", "category", "tags",
            "permission", "source_doc", "version", "department"]
    return dict(zip(keys, row))


def _insert_items(conn, group_id: int, data: dict):
    questions: list[str] = [q.strip() for q in data["questions"] if q and q.strip()]
    if not questions:
        raise ValueError("至少需要一个问法")
    vectors = embeddings.embed_texts(questions)
    with conn.cursor() as cur:
        for i, (q, vec) in enumerate(zip(questions, vectors)):
            cur.execute(
                """
                INSERT INTO qa_items
                  (group_id, question, is_primary, answer, category, tags,
                   permission, source_doc, version, department, embedding)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::vector)
                """,
                (group_id, q, i == 0, data.get("answer", ""), data.get("category", ""),
                 data.get("tags", ""), data.get("permission", "公开"),
                 data.get("source_doc", ""), data.get("version", ""),
                 data.get("department", ""), vec_literal(vec)),
            )


def create_group(data: dict) -> int:
    with get_pool().connection() as conn:
        gid = conn.execute("SELECT nextval('qa_group_seq')").fetchone()[0]
        _insert_items(conn, gid, data)
    return gid


def update_group(group_id: int, data: dict):
    """整组替换：删除旧行 → 用新内容重新向量化写入（保留 group_id）。"""
    with get_pool().connection() as conn:
        conn.execute("DELETE FROM qa_items WHERE group_id = %s", (group_id,))
        _insert_items(conn, group_id, data)


def delete_group(group_id: int):
    with get_pool().connection() as conn:
        conn.execute("DELETE FROM qa_items WHERE group_id = %s", (group_id,))


# ---------------- 未命中 / 反馈 ----------------

def log_miss(question: str, rewritten: str, top_score: float, reason: str, answered: str = ""):
    """同一改写问题若已存在 open 记录则累加次数，否则新建。"""
    with get_pool().connection() as conn:
        row = conn.execute(
            "SELECT id FROM miss_log WHERE rewritten = %s AND status = 'open' LIMIT 1",
            (rewritten,),
        ).fetchone()
        if row:
            conn.execute(
                "UPDATE miss_log SET count = count + 1, updated_at = now() WHERE id = %s",
                (row[0],),
            )
        else:
            conn.execute(
                """INSERT INTO miss_log (question, rewritten, top_score, reason, answered)
                   VALUES (%s,%s,%s,%s,%s)""",
                (question, rewritten, top_score, reason, answered),
            )


def list_misses(status: str = "open", limit: int = 200) -> list[dict]:
    with get_pool().connection() as conn:
        rows = conn.execute(
            """SELECT id, question, rewritten, top_score, status, reason, answered,
                      count, created_at, updated_at,
                      resolved_at, resolution, resolved_group_id, resolution_note
               FROM miss_log WHERE status = %s
               ORDER BY count DESC, updated_at DESC LIMIT %s""",
            (status, limit),
        ).fetchall()
    keys = ["id", "question", "rewritten", "top_score", "status", "reason",
            "answered", "count", "created_at", "updated_at",
            "resolved_at", "resolution", "resolved_group_id", "resolution_note"]
    out = []
    for r in rows:
        d = dict(zip(keys, r))
        for k in ("created_at", "updated_at", "resolved_at"):
            d[k] = d[k].isoformat() if d[k] else None
        out.append(d)
    return out


def set_miss_status(miss_id: int, status: str, resolution: str | None = None,
                    group_id: int | None = None, note: str | None = None):
    with get_pool().connection() as conn:
        if status == "resolved":
            conn.execute(
                """UPDATE miss_log SET status = 'resolved', resolved_at = now(),
                       resolution = %s, resolved_group_id = %s, resolution_note = %s,
                       updated_at = now()
                   WHERE id = %s""",
                (resolution, group_id, note, miss_id),
            )
        elif status == "open":
            # 退回待处理：清掉解决痕迹
            conn.execute(
                """UPDATE miss_log SET status = 'open', resolved_at = NULL, resolution = NULL,
                       resolved_group_id = NULL, resolution_note = NULL, updated_at = now()
                   WHERE id = %s""",
                (miss_id,),
            )
        else:
            conn.execute(
                "UPDATE miss_log SET status = %s, updated_at = now() WHERE id = %s",
                (status, miss_id),
            )


# ---------------- 提问日志（命中率统计） ----------------

def log_query(question: str, rewritten: str, answerable: bool,
              top_score: float, category: str = "") -> int:
    with get_pool().connection() as conn:
        row = conn.execute(
            """INSERT INTO query_log (question, rewritten, answerable, top_score, category)
               VALUES (%s,%s,%s,%s,%s) RETURNING id""",
            (question, rewritten, answerable, top_score, category or None),
        ).fetchone()
    return row[0]


def set_query_vote(query_id: int, vote: str):
    with get_pool().connection() as conn:
        conn.execute("UPDATE query_log SET vote = %s WHERE id = %s", (vote, query_id))
