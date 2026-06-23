"""检索编排：向量召回 + ILIKE 并行 → 合并去重 → 重排 → 阈值兜底。"""
from . import config, embeddings, rerank
from .db import get_pool, vec_literal

_COLS = "id, group_id, question, is_primary, answer, category, tags, permission, source_doc, version, department"


def _row_to_dict(row) -> dict:
    keys = ["id", "group_id", "question", "is_primary", "answer", "category",
            "tags", "permission", "source_doc", "version", "department"]
    return dict(zip(keys, row))


def _vector_search(query_vec, topk: int) -> list[dict]:
    sql = f"SELECT {_COLS} FROM qa_items WHERE active ORDER BY embedding <=> %s::vector LIMIT %s"
    with get_pool().connection() as conn:
        rows = conn.execute(sql, (vec_literal(query_vec), topk)).fetchall()
    return [_row_to_dict(r) for r in rows]


def _keyword_search(keywords: list[str], limit: int = 20) -> list[dict]:
    """对每个关键词在 question / tags 上做 ILIKE 字面匹配，专治精确术语。"""
    if not keywords:
        return []
    clauses, params = [], []
    for kw in keywords:
        clauses.append("(question ILIKE %s OR tags ILIKE %s)")
        params.extend([f"%{kw}%", f"%{kw}%"])
    where = " OR ".join(clauses)
    sql = f"SELECT {_COLS} FROM qa_items WHERE ({where}) AND active LIMIT %s"
    params.append(limit)
    with get_pool().connection() as conn:
        rows = conn.execute(sql, params).fetchall()
    return [_row_to_dict(r) for r in rows]


def retrieve(raw_question: str, standalone_question: str, keywords: list[str]) -> dict:
    """双查询检索：原始问题接住"话题切换"，改写问题接住"追问"，两路都跑、合并、
    重排时对两个查询各打分取最高，互不拖累。
    返回 {"items": [...去重后的top组...], "top_score": float, "answerable": bool}。
    """
    # 去重查询（原始与改写相同则只用一个）
    queries = [standalone_question]
    if raw_question and raw_question.strip() and raw_question.strip() != standalone_question.strip():
        queries.append(raw_question)

    # 批量向量化所有查询（一次 API 调用）
    qvecs = embeddings.embed_texts(queries)

    # 多路召回 + 关键词，按 id 合并去重
    pool: dict[int, dict] = {}
    for qv in qvecs:
        for it in _vector_search(qv, config.VECTOR_TOPK):
            pool[it["id"]] = it
    for it in _keyword_search(keywords):
        pool[it["id"]] = it
    candidates = list(pool.values())
    if not candidates:
        return {"items": [], "top_score": 0.0, "answerable": False}

    # 重排：对每个查询各重排一次，每个候选取它在各查询下的最高分
    docs = [c["question"] for c in candidates]
    best = [0.0] * len(candidates)
    for q in queries:
        for idx, score in rerank.rerank(q, docs):
            if score > best[idx]:
                best[idx] = score
    for i, c in enumerate(candidates):
        c["_score"] = best[i]
    candidates.sort(key=lambda c: c.get("_score", 0.0), reverse=True)

    # 按 group_id 去重，保留每组最高分，取 FINAL_TOPK 组
    seen, final = set(), []
    for c in candidates:
        if c["group_id"] in seen:
            continue
        seen.add(c["group_id"])
        final.append(c)
        if len(final) >= config.FINAL_TOPK:
            break

    top_score = final[0].get("_score", 0.0) if final else 0.0
    answerable = top_score >= config.RERANK_THRESHOLD
    return {"items": final, "top_score": top_score, "answerable": answerable}
