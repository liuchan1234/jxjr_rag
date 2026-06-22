"""bge-reranker-v2-m3 重排，走 SiliconFlow /rerank 接口。

输入用户问题 + 一批候选文本，返回每条的绝对相关性分数（0~1），
用于精排和阈值兜底判断。
"""
import httpx

from . import config

_TIMEOUT = httpx.Timeout(60.0)


def rerank(query: str, documents: list[str], top_n: int | None = None) -> list[tuple[int, float]]:
    """返回 [(原始下标, 相关性分数), ...]，按分数从高到低排序。"""
    if not documents:
        return []
    url = f"{config.SILICONFLOW_BASE_URL}/rerank"
    headers = {"Authorization": f"Bearer {config.SILICONFLOW_API_KEY}"}
    payload = {
        "model": config.RERANK_MODEL,
        "query": query,
        "documents": documents,
        "top_n": top_n or len(documents),
        "return_documents": False,
    }
    with httpx.Client(timeout=_TIMEOUT) as client:
        resp = client.post(url, headers=headers, json=payload)
        resp.raise_for_status()
        results = resp.json()["results"]
    out = [(r["index"], float(r["relevance_score"])) for r in results]
    out.sort(key=lambda x: x[1], reverse=True)
    return out
