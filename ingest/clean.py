"""读取并清洗源数据（xlsx / csv），输出标准化的问答组。

固定 9 列顺序（与你的数据一致）：
  0 标准问  1 相似问  2 标准答  3 知识分类  4 知识标签
  5 适用权限  6 来源文档  7 版本号  8 责任部门

要点：
- xlsx 用 openpyxl、csv 用 csv 模块解析，二者都能正确处理"带引号的多行字段"，
  不会出现按行 split 把一条答案拆成两条的问题。
- csv 自动尝试 GBK / UTF-8 解码（你的原始文件是 GBK）。
- 相似问按 ; ； 拆成多条问法，与标准问共享同一答案和 metadata。
"""
import csv
import io
import pathlib
import re

import openpyxl

FIELDS = ["std_q", "sim_q", "answer", "category", "tags",
          "permission", "source_doc", "version", "department"]

_SPLIT_RE = re.compile(r"[;；]+")


def _clean_cell(v) -> str:
    if v is None:
        return ""
    return str(v).replace("\r\n", "\n").strip()


def _split_questions(std_q: str, sim_q: str) -> list[tuple[str, bool]]:
    """返回 [(问法, 是否为标准问), ...]，去重去空。"""
    out: list[tuple[str, bool]] = []
    seen = set()
    if std_q:
        out.append((std_q, True))
        seen.add(std_q)
    for q in _SPLIT_RE.split(sim_q):
        q = q.strip()
        if q and q not in seen:
            out.append((q, False))
            seen.add(q)
    return out


def _rows_from_xlsx(path: pathlib.Path):
    wb = openpyxl.load_workbook(path, data_only=True, read_only=True)
    for ws in wb.worksheets:
        for row in ws.iter_rows(values_only=True):
            yield [_clean_cell(c) for c in (list(row) + [""] * 9)[:9]]
    wb.close()


def _read_text_smart(path: pathlib.Path) -> str:
    raw = path.read_bytes()
    for enc in ("utf-8-sig", "gbk", "gb18030", "utf-8"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _rows_from_csv(path: pathlib.Path):
    text = _read_text_smart(path)
    reader = csv.reader(io.StringIO(text))
    for row in reader:
        yield [_clean_cell(c) for c in (list(row) + [""] * 9)[:9]]


def parse_file_detailed(path: pathlib.Path) -> dict:
    """解析单个文件，返回 {"groups": [...], "stats": {...}}，stats 记录跳过情况。"""
    if path.suffix.lower() in (".xlsx", ".xlsm"):
        rows = _rows_from_xlsx(path)
    elif path.suffix.lower() in (".csv", ".tsv"):
        rows = _rows_from_csv(path)
    else:
        return {"groups": [], "stats": {"skipped_empty": 0, "skipped_no_answer": 0}}

    groups = []
    skipped_empty = 0
    skipped_no_answer = 0
    for cells in rows:
        rec = dict(zip(FIELDS, cells))
        # 跳过表头行与空行
        if rec["std_q"] in ("标准问", "") and not rec["sim_q"]:
            skipped_empty += 1
            continue
        if not rec["answer"]:
            skipped_no_answer += 1
            continue
        questions = _split_questions(rec["std_q"], rec["sim_q"])
        if not questions:
            skipped_empty += 1
            continue
        groups.append({
            "questions": questions,
            "answer": rec["answer"],
            "category": rec["category"],
            "tags": rec["tags"],
            "permission": rec["permission"] or "公开",
            "source_doc": rec["source_doc"],
            "version": rec["version"],
            "department": rec["department"],
        })
    return {"groups": groups,
            "stats": {"skipped_empty": skipped_empty, "skipped_no_answer": skipped_no_answer}}


def parse_file(path: pathlib.Path) -> list[dict]:
    """解析单个文件，返回问答组列表。每组含 questions(多问法) + 共享字段。"""
    return parse_file_detailed(path)["groups"]


def parse_dir(data_dir: str) -> list[dict]:
    base = pathlib.Path(data_dir)
    all_groups = []
    for p in sorted(base.glob("*")):
        if p.suffix.lower() in (".xlsx", ".xlsm", ".csv", ".tsv"):
            g = parse_file(p)
            print(f"[clean] {p.name}: {len(g)} 组问答")
            all_groups.extend(g)
    return all_groups
