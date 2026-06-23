"""命中率统计聚合：所有数字都来自 query_log 表。"""
import csv
import io

from .db import get_pool


def _where(days: int):
    """days<=0 表示全部；否则限定最近 N 天。"""
    if days and days > 0:
        return "WHERE created_at >= now() - make_interval(days => %s)", [days]
    return "", []


def dashboard(days: int = 30) -> dict:
    where, params = _where(days)
    with get_pool().connection() as conn:
        # 核心指标
        summary = conn.execute(
            f"""
            SELECT
              count(*)                                    AS total,
              count(*) FILTER (WHERE answerable)          AS answered,
              count(*) FILTER (WHERE NOT answerable)      AS refused,
              count(*) FILTER (WHERE vote = 'up')         AS up,
              count(*) FILTER (WHERE vote = 'down')       AS down
            FROM query_log {where}
            """, params).fetchone()

        # 按天趋势
        trend = conn.execute(
            f"""
            SELECT to_char(date_trunc('day', created_at), 'MM-DD') AS d,
                   count(*) AS total,
                   count(*) FILTER (WHERE answerable) AS answered
            FROM query_log {where}
            GROUP BY date_trunc('day', created_at)
            ORDER BY date_trunc('day', created_at)
            """, params).fetchall()

        # 高频未命中 Top10
        top_misses = conn.execute(
            f"""
            SELECT coalesce(rewritten, question) AS q, count(*) AS c
            FROM query_log {where} {'AND' if where else 'WHERE'} NOT answerable
            GROUP BY coalesce(rewritten, question)
            ORDER BY c DESC LIMIT 10
            """, params).fetchall()

        # 分类拒答分布 Top10
        by_category = conn.execute(
            f"""
            SELECT coalesce(nullif(category, ''), '未分类') AS cat, count(*) AS c
            FROM query_log {where} {'AND' if where else 'WHERE'} NOT answerable
            GROUP BY coalesce(nullif(category, ''), '未分类')
            ORDER BY c DESC LIMIT 10
            """, params).fetchall()

        # 热门问题榜（最常被问，含已答+未答）Top10
        top_questions = conn.execute(
            f"""
            SELECT coalesce(rewritten, question) AS q,
                   count(*) AS c,
                   round(count(*) FILTER (WHERE answerable)::numeric / count(*) * 100)::int AS hit,
                   count(*) FILTER (WHERE vote = 'up')   AS up,
                   count(*) FILTER (WHERE vote = 'down') AS down
            FROM query_log {where}
            GROUP BY coalesce(rewritten, question)
            ORDER BY c DESC LIMIT 10
            """, params).fetchall()

        # 最差评回答榜（已答但被点踩最多）Top10
        worst_answers = conn.execute(
            f"""
            SELECT coalesce(rewritten, question) AS q,
                   count(*) FILTER (WHERE vote = 'down') AS down,
                   count(*) AS asked,
                   round(avg(top_score)::numeric, 3) AS avg_score
            FROM query_log {where} {'AND' if where else 'WHERE'} answerable
            GROUP BY coalesce(rewritten, question)
            HAVING count(*) FILTER (WHERE vote = 'down') > 0
            ORDER BY down DESC, avg_score ASC LIMIT 10
            """, params).fetchall()

        # 热门分类榜（被问最多的分类）Top10
        top_categories = conn.execute(
            f"""
            SELECT coalesce(nullif(category, ''), '未分类') AS cat,
                   count(*) AS c,
                   round(count(*) FILTER (WHERE answerable)::numeric / count(*) * 100)::int AS hit
            FROM query_log {where}
            GROUP BY coalesce(nullif(category, ''), '未分类')
            ORDER BY c DESC LIMIT 10
            """, params).fetchall()

    total, answered, refused, up, down = summary
    hit_rate = round(answered / total * 100, 1) if total else 0.0
    satisfaction = round(up / (up + down) * 100, 1) if (up + down) else None

    return {
        "summary": {
            "total": total, "answered": answered, "refused": refused,
            "up": up, "down": down,
            "hit_rate": hit_rate, "satisfaction": satisfaction,
        },
        "trend": [{"date": d, "total": t, "answered": a} for d, t, a in trend],
        "top_misses": [{"question": q, "count": c} for q, c in top_misses],
        "by_category": [{"category": cat, "count": c} for cat, c in by_category],
        "top_questions": [
            {"question": q, "count": c, "hit": int(hit), "up": up, "down": down}
            for q, c, hit, up, down in top_questions
        ],
        "worst_answers": [
            {"question": q, "down": down, "asked": asked,
             "avg_score": float(avg) if avg is not None else None}
            for q, down, asked, avg in worst_answers
        ],
        "top_categories": [
            {"category": cat, "count": c, "hit": int(hit)} for cat, c, hit in top_categories
        ],
    }


def export_queries(days: int = 0, answerable: str = "all") -> bytes:
    """把真实提问导成 CSV（按问题去重、带提问次数），附待填的评测列。
    带 UTF-8 BOM，Excel 直接打开不乱码。"""
    where, params = _where(days)
    cond = []
    if where:
        cond.append(where.replace("WHERE ", ""))
    if answerable == "yes":
        cond.append("answerable")
    elif answerable == "no":
        cond.append("NOT answerable")
    where_sql = ("WHERE " + " AND ".join(cond)) if cond else ""
    sql = f"""
        SELECT coalesce(rewritten, question) AS q, count(*) AS c,
               count(*) FILTER (WHERE answerable) AS ans, max(category) AS cat
        FROM query_log {where_sql}
        GROUP BY coalesce(rewritten, question)
        ORDER BY c DESC
    """
    with get_pool().connection() as conn:
        rows = conn.execute(sql, params).fetchall()

    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["问题", "提问次数", "是否答上过", "分类",
                "期望答案要点(待填)", "是否应答 应答/应拒(待填)", "命中是否正确(待填)", "备注"])
    for q, c, ans, cat in rows:
        status = "是" if ans == c else ("否" if ans == 0 else "部分")
        w.writerow([q, c, status, cat or "", "", "", "", ""])
    bom = "﻿"   # Excel 靠它识别 UTF-8，避免中文乱码
    return (bom + buf.getvalue()).encode("utf-8")


def purge(days: int) -> int:
    """删除 N 天前的提问记录，返回删除条数。"""
    with get_pool().connection() as conn:
        cur = conn.execute(
            "DELETE FROM query_log WHERE created_at < now() - make_interval(days => %s)",
            (days,),
        )
        return cur.rowcount
