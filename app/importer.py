"""网页端数据导入：上传 → 校验预览（dry-run）→ 后台导入 + 进度。

两段式：
  1. validate(): 解析上传文件、出体检报告，不写库；解析结果暂存在 PENDING。
  2. commit():   起后台线程做向量化入库，进度记录在 JOBS，前端轮询。
导入方式 mode：append(追加，按标准问去重) / replace(清空后全量重建)。
"""
import os
import pathlib
import tempfile
import threading
import uuid

from ingest import clean
from . import embeddings
from .db import get_pool, vec_literal

# 内存态（单实例够用，重启即清空）
PENDING: dict[str, dict] = {}   # upload_id -> {"groups": [...]}
JOBS: dict[str, dict] = {}      # job_id    -> {"state","total","done","inserted","skipped","error"}

_BATCH = 64


def _save_temp(filename: str, data: bytes) -> pathlib.Path:
    suffix = pathlib.Path(filename).suffix.lower() or ".xlsx"
    fd, path = tempfile.mkstemp(suffix=suffix)
    with os.fdopen(fd, "wb") as f:
        f.write(data)
    return pathlib.Path(path)


def _existing_questions() -> set[str]:
    with get_pool().connection() as conn:
        rows = conn.execute("SELECT question FROM qa_items").fetchall()
    return {r[0] for r in rows}


def validate(files: list[tuple[str, bytes]]) -> dict:
    """解析并体检上传文件，返回报告 + upload_id（供 commit 引用）。"""
    existing = _existing_questions()
    file_reports = []
    all_groups: list[dict] = []
    for name, data in files:
        p = _save_temp(name, data)
        try:
            detail = clean.parse_file_detailed(p)
        finally:
            p.unlink(missing_ok=True)
        groups = detail["groups"]
        dup = sum(1 for g in groups if g["questions"][0][0] in existing)
        file_reports.append({
            "filename": name,
            "valid_groups": len(groups),
            "new_groups": len(groups) - dup,
            "duplicate_groups": dup,
            "total_questions": sum(len(g["questions"]) for g in groups),
            "skipped_no_answer": detail["stats"]["skipped_no_answer"],
            "skipped_empty": detail["stats"]["skipped_empty"],
        })
        all_groups.extend(groups)

    upload_id = uuid.uuid4().hex
    PENDING[upload_id] = {"groups": all_groups}
    return {
        "upload_id": upload_id,
        "files": file_reports,
        "total_groups": len(all_groups),
        "total_questions": sum(len(g["questions"]) for g in all_groups),
    }


def commit(upload_id: str, mode: str) -> str:
    data = PENDING.pop(upload_id, None)
    if data is None:
        raise KeyError("upload expired")
    job_id = uuid.uuid4().hex
    JOBS[job_id] = {"state": "running", "total": 0, "done": 0,
                    "inserted": 0, "skipped": 0, "error": None}
    t = threading.Thread(target=_run_import, args=(job_id, data["groups"], mode), daemon=True)
    t.start()
    return job_id


def _run_import(job_id: str, groups: list[dict], mode: str):
    job = JOBS[job_id]
    try:
        pool = get_pool()
        with pool.connection() as conn:
            if mode == "replace":
                conn.execute("TRUNCATE qa_items;")
                conn.execute("ALTER SEQUENCE qa_group_seq RESTART WITH 1;")
                target = groups
            else:  # append：按标准问去重
                existing = _existing_questions()
                target, skipped = [], 0
                for g in groups:
                    if g["questions"][0][0] in existing:
                        skipped += 1
                    else:
                        target.append(g)
                job["skipped"] = skipped

            # 展开成 (group_idx, question, is_primary, group) 列表
            items = []
            for gi, g in enumerate(target):
                for q, is_primary in g["questions"]:
                    items.append((gi, q, is_primary, g))
            job["total"] = len(items)

            group_ids = {gi: conn.execute("SELECT nextval('qa_group_seq')").fetchone()[0]
                         for gi in range(len(target))}

            for start in range(0, len(items), _BATCH):
                chunk = items[start:start + _BATCH]
                vectors = embeddings.embed_texts([c[1] for c in chunk])
                with conn.cursor() as cur:
                    for (gi, q, is_primary, g), vec in zip(chunk, vectors):
                        cur.execute(
                            """
                            INSERT INTO qa_items
                              (group_id, question, is_primary, answer, category, tags,
                               permission, source_doc, version, department, embedding)
                            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::vector)
                            """,
                            (group_ids[gi], q, is_primary, g["answer"], g["category"],
                             g["tags"], g["permission"], g["source_doc"], g["version"],
                             g["department"], vec_literal(vec)),
                        )
                job["done"] += len(chunk)
                job["inserted"] += len(chunk)
        job["state"] = "done"
    except Exception as e:  # noqa: BLE001
        job["state"] = "error"
        job["error"] = str(e)
