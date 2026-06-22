"""把清洗后的问答组向量化并写入 Postgres。

用法（在项目根目录执行）：
    python -m ingest.ingest --data data            # 增量导入
    python -m ingest.ingest --data data --reset    # 清空后全量重建

注意：建库与查询都用同一个 bge-m3，向量空间一致，不可混用其它模型。
"""
import argparse

from app import embeddings
from app.db import get_pool, init_db, vec_literal
from . import clean

BATCH = 64


def _flatten(groups: list[dict]) -> list[dict]:
    """展开成 qa_items 级别的行；group_id 在写入时分配。"""
    items = []
    for gi, g in enumerate(groups):
        for q, is_primary in g["questions"]:
            items.append({
                "group_idx": gi,
                "question": q,
                "is_primary": is_primary,
                "answer": g["answer"],
                "category": g["category"],
                "tags": g["tags"],
                "permission": g["permission"],
                "source_doc": g["source_doc"],
                "version": g["version"],
                "department": g["department"],
            })
    return items


def run(data_dir: str, reset: bool):
    init_db()
    groups = clean.parse_dir(data_dir)
    items = _flatten(groups)
    print(f"[ingest] 共 {len(groups)} 组、{len(items)} 条问法待入库")
    if not items:
        return

    pool = get_pool()
    with pool.connection() as conn:
        if reset:
            conn.execute("TRUNCATE qa_items;")
            conn.execute("ALTER SEQUENCE qa_group_seq RESTART WITH 1;")
            print("[ingest] 已清空旧数据")

        # 为每个 group 分配一个 group_id
        group_ids = {}
        for gi in range(len(groups)):
            gid = conn.execute("SELECT nextval('qa_group_seq')").fetchone()[0]
            group_ids[gi] = gid

        # 分批向量化 + 写入
        done = 0
        for start in range(0, len(items), BATCH):
            chunk = items[start:start + BATCH]
            vectors = embeddings.embed_texts([c["question"] for c in chunk])
            with conn.cursor() as cur:
                for c, vec in zip(chunk, vectors):
                    cur.execute(
                        """
                        INSERT INTO qa_items
                          (group_id, question, is_primary, answer, category, tags,
                           permission, source_doc, version, department, embedding)
                        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::vector)
                        """,
                        (group_ids[c["group_idx"]], c["question"], c["is_primary"],
                         c["answer"], c["category"], c["tags"], c["permission"],
                         c["source_doc"], c["version"], c["department"], vec_literal(vec)),
                    )
            done += len(chunk)
            print(f"[ingest] 进度 {done}/{len(items)}")
    print("[ingest] 完成")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default="data", help="源数据目录")
    ap.add_argument("--reset", action="store_true", help="清空后全量重建")
    args = ap.parse_args()
    run(args.data, args.reset)
