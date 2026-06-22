"""源 PDF 补全管理：从知识库扫出引用的文件名，比对 docs/ 标缺失，支持上传。"""
import pathlib

from . import config
from .db import get_pool
from .sources import _FILE_RE   # 复用同一套文件名提取规则


def _dir() -> pathlib.Path:
    d = pathlib.Path(config.PDF_DIR)
    d.mkdir(parents=True, exist_ok=True)
    return d


def referenced_filenames() -> list[str]:
    """扫全库 source_doc，提取并去重所有被引用的文件名（拆开被拼接的多文件）。"""
    with get_pool().connection() as conn:
        rows = conn.execute(
            "SELECT DISTINCT source_doc FROM qa_items WHERE coalesce(source_doc,'') <> ''"
        ).fetchall()
    names: list[str] = []
    seen = set()
    for (sd,) in rows:
        for m in _FILE_RE.findall(sd or ""):
            if m not in seen:
                seen.add(m)
                names.append(m)
    return sorted(names)


def _safe_name(name: str) -> str:
    """只取文件名部分，防止路径穿越。"""
    return pathlib.Path(name).name


def list_status() -> dict:
    refs = referenced_filenames()
    d = _dir()
    present_set = {p.name for p in d.iterdir() if p.is_file()}
    referenced = [{"name": n, "present": n in present_set} for n in refs]
    extra = sorted(present_set - set(refs))   # 已上传但库里没引用的
    missing = sum(1 for r in referenced if not r["present"])
    return {
        "referenced": referenced,
        "extra": extra,
        "total": len(refs),
        "present": len(refs) - missing,
        "missing": missing,
    }


def save_pdf(name: str, data: bytes) -> str:
    """按指定（标准）文件名存盘，保证与库里来源名精确对上。"""
    fn = _safe_name(name)
    if not fn:
        raise ValueError("文件名无效")
    (_dir() / fn).write_bytes(data)
    return fn


def delete_pdf(name: str):
    fn = _safe_name(name)
    target = _dir() / fn
    if target.is_file():
        target.unlink()


def bulk_upload(files: list[tuple[str, bytes]]) -> dict:
    """批量：按上传文件自身的文件名去匹配引用清单，能对上的存盘。"""
    refs = set(referenced_filenames())
    saved, unmatched = [], []
    for name, data in files:
        fn = _safe_name(name)
        if fn in refs:
            save_pdf(fn, data)
            saved.append(fn)
        else:
            unmatched.append(fn)
    return {"saved": saved, "unmatched": unmatched}
