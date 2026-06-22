"""bge-m3 向量化，走 SiliconFlow（OpenAI 兼容 /embeddings 接口）。"""
import httpx

from . import config

_TIMEOUT = httpx.Timeout(60.0)


def embed_texts(texts: list[str]) -> list[list[float]]:
    """批量把文本转成向量。建库与查询都走这里，保证同一向量空间。"""
    if not texts:
        return []
    url = f"{config.SILICONFLOW_BASE_URL}/embeddings"
    headers = {"Authorization": f"Bearer {config.SILICONFLOW_API_KEY}"}
    payload = {"model": config.EMBED_MODEL, "input": texts, "encoding_format": "float"}
    with httpx.Client(timeout=_TIMEOUT) as client:
        resp = client.post(url, headers=headers, json=payload)
        resp.raise_for_status()
        data = resp.json()["data"]
    # SiliconFlow 返回顺序与输入一致，但稳妥起见按 index 排序
    data.sort(key=lambda d: d["index"])
    return [d["embedding"] for d in data]


def embed_one(text: str) -> list[float]:
    return embed_texts([text])[0]
