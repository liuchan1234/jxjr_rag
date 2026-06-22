"""文档生命周期管理：来源文件目录、引用统计、废弃（软/硬）、恢复。

设计要点（不建关联表，靠"独占 vs 共享"分类保证正确）：
- 一条问答的 source_doc 可能引用多个文件。
- "独占"=只引用本文件的问答；"共享"=同时引用了别的文件的问答。
- 废弃只动"独占"问答（软归档/硬删），"共享"问答一律不动、仅提示，交人工判断。
- 软归档恢复时，只恢复"独占且当前停用"的问答，映射唯一、无歧义。
"""
import pathlib

from . import config, pdfs
from .db import get_pool
from .sources import _FILE_RE


def _extract(sd: str) -> set[str]:
    return set(_FILE_RE.findall(sd or ""))


def sync_catalog():
    """为库中出现的每个引用文件名补建一条 documents 记录（已存在则跳过）。"""
    names = pdfs.referenced_filenames()
    if not names:
        return
    with get_pool().connection() as conn:
        for n in names:
            conn.execute(
                "INSERT INTO documents (filename) VALUES (%s) ON CONFLICT (filename) DO NOTHING",
                (n,),
            )


def list_documents() -> list[dict]:
    sync_catalog()
    pdf_dir = pathlib.Path(config.PDF_DIR)
    present = {p.name for p in pdf_dir.iterdir() if p.is_file()} if pdf_dir.is_dir() else set()

    with get_pool().connection() as conn:
        docs = conn.execute(
            "SELECT filename, status, deprecated_at FROM documents ORDER BY status, filename"
        ).fetchall()
        rows = conn.execute("SELECT source_doc, active FROM qa_items").fetchall()

    total: dict[str, int] = {}
    active: dict[str, int] = {}
    for sd, act in rows:
        for fn in _extract(sd):
            total[fn] = total.get(fn, 0) + 1
            if act:
                active[fn] = active.get(fn, 0) + 1

    out = []
    for filename, status, dep_at in docs:
        out.append({
            "filename": filename,
            "status": status,
            "deprecated_at": dep_at.isoformat() if dep_at else None,
            "pdf_present": filename in present,
            "total_qa": total.get(filename, 0),
            "active_qa": active.get(filename, 0),
        })
    return out


def _classify(filename: str):
    """返回 (solo_ids, shared_ids)：独占本文件 / 同时引用其它文件的问答 id。"""
    with get_pool().connection() as conn:
        rows = conn.execute(
            "SELECT id, source_doc FROM qa_items WHERE source_doc ILIKE %s",
            (f"%{filename}%",),
        ).fetchall()
    solo, shared = [], []
    for qid, sd in rows:
        fns = _extract(sd)
        if filename not in fns:      # ILIKE 误匹配，跳过
            continue
        (solo if len(fns) <= 1 else shared).append(qid)
    return solo, shared


def impact(filename: str) -> dict:
    solo, shared = _classify(filename)
    return {"filename": filename, "solo": len(solo), "shared": len(shared)}


def disable(filename: str) -> dict:
    """停用（软归档）：把独占本文件的问答停用、从检索排除，可恢复。共享问答不动。"""
    solo, shared = _classify(filename)
    with get_pool().connection() as conn:
        if solo:
            conn.execute("UPDATE qa_items SET active = FALSE WHERE id = ANY(%s)", (solo,))
        conn.execute(
            "UPDATE documents SET status = 'disabled', deprecated_at = now() WHERE filename = %s",
            (filename,),
        )
    return {"affected": len(solo), "shared_skipped": len(shared)}


def enable(filename: str) -> dict:
    """启用（恢复）：把"独占本文件且当前停用"的问答重新启用，文档状态置回 active。"""
    with get_pool().connection() as conn:
        rows = conn.execute(
            "SELECT id, source_doc FROM qa_items WHERE active = FALSE AND source_doc ILIKE %s",
            (f"%{filename}%",),
        ).fetchall()
        ids = [qid for qid, sd in rows
               if filename in _extract(sd) and len(_extract(sd)) <= 1]
        if ids:
            conn.execute("UPDATE qa_items SET active = TRUE WHERE id = ANY(%s)", (ids,))
        conn.execute(
            "UPDATE documents SET status = 'active', deprecated_at = NULL WHERE filename = %s",
            (filename,),
        )
    return {"restored": len(ids)}


def discard(filename: str, drop_pdf: bool = True) -> dict:
    """废弃（硬删除）：永久删除独占本文件的问答及向量，并删 PDF。共享问答不动。"""
    solo, shared = _classify(filename)
    with get_pool().connection() as conn:
        if solo:
            conn.execute("DELETE FROM qa_items WHERE id = ANY(%s)", (solo,))
        conn.execute(
            "UPDATE documents SET status = 'discarded', deprecated_at = now() WHERE filename = %s",
            (filename,),
        )
    if drop_pdf:
        pdfs.delete_pdf(filename)
    return {"affected": len(solo), "shared_skipped": len(shared)}
