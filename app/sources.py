"""来源文档处理：从命中条目里整理来源，拆分被拼接的多文件名，
并在 PDF_DIR 里存在对应文件时给出可点击链接。"""
import json
import pathlib
import re

from . import config

_FILE_RE = re.compile(r"[^，,；;／/\s]+?\.(?:pdf|docx|doc|xlsx)", re.IGNORECASE)


def _split_filenames(raw: str) -> list[str]:
    if not raw:
        return []
    found = _FILE_RE.findall(raw)
    if found:
        return list(dict.fromkeys(found))  # 去重保序
    return [raw.strip()]


def _pdf_url(filename: str) -> str | None:
    """PDF_DIR 下存在同名文件才给链接，否则返回 None（前端只显示文件名）。"""
    base = pathlib.Path(config.PDF_DIR)
    target = base / filename
    if target.is_file():
        return f"/docs/{filename}"
    return None


def filter_relevant(items: list[dict], ratio: float) -> list[dict]:
    """只保留重排分 ≥ 最高分×ratio 的条目，滤掉"陪跑"候选；至少保留最高分那条。
    仅用于显示来源，不影响检索与答案。"""
    if not items:
        return items
    scored = [it.get("_score") for it in items if it.get("_score") is not None]
    if not scored:
        return items
    cutoff = max(scored) * ratio
    kept = [it for it in items if it.get("_score", 0) >= cutoff]
    return kept or [max(items, key=lambda x: x.get("_score", 0))]


def build_sources(items: list[dict]) -> list[dict]:
    out, seen = [], set()
    for it in items:
        for fn in _split_filenames(it.get("source_doc") or ""):
            if fn in seen:
                continue
            seen.add(fn)
            out.append({
                "name": fn,
                "url": _pdf_url(fn),
                "version": it.get("version") or "",
                "category": it.get("category") or "",
                "department": it.get("department") or "",
            })
    return out


def sse(obj: dict) -> str:
    return "data: " + json.dumps(obj, ensure_ascii=False) + "\n\n"
