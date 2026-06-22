"""Postgres 连接池 + pgvector 辅助。

向量统一以字符串字面量 + ::vector 强制转换的方式传参，
不依赖某个 pgvector-python 版本对 list 的适配，最稳。
"""
import pathlib
import psycopg
from psycopg_pool import ConnectionPool

from . import config

_pool: ConnectionPool | None = None


def get_pool() -> ConnectionPool:
    global _pool
    if _pool is None:
        _pool = ConnectionPool(
            conninfo=config.DATABASE_URL,
            min_size=1,
            max_size=10,
            kwargs={"autocommit": True},
            open=True,
        )
    return _pool


def vec_literal(v: list[float]) -> str:
    """把向量转成 pgvector 接受的字符串字面量，如 '[0.1,0.2,...]'。"""
    return "[" + ",".join(repr(float(x)) for x in v) + "]"


def init_db() -> None:
    """启动时建扩展 + 建表（幂等）。"""
    schema_path = pathlib.Path(__file__).parent / "schema.sql"
    sql = schema_path.read_text(encoding="utf-8")
    # 先去掉 -- 行注释（注释里可能含 ;，会干扰拆分），再按 ; 拆成单条语句
    no_comment = "\n".join(
        line[: line.find("--")] if "--" in line else line
        for line in sql.splitlines()
    )
    # psycopg3 的 execute 一次只能跑一条语句，逐条执行
    statements = [s.strip() for s in no_comment.split(";") if s.strip()]
    with psycopg.connect(config.DATABASE_URL, autocommit=True) as conn:
        conn.execute("CREATE EXTENSION IF NOT EXISTS vector;")
        for stmt in statements:
            conn.execute(stmt)
