"""DeepSeek V3，走你自己的中转站（OpenAI 兼容 /chat/completions）。

提供两个能力：
1. rewrite_and_extract：把多轮追问改写成独立问题，并抽取关键词（供 ILIKE 用）。
2. generate_answer_stream：基于检索到的标准答，流式生成最终回答，且禁止编造。
"""
import json
import re
from typing import Iterator

import httpx

from . import config

_TIMEOUT = httpx.Timeout(120.0)


def _chat(messages: list[dict], temperature: float = 0.2) -> str:
    url = f"{config.DEEPSEEK_BASE_URL}/chat/completions"
    headers = {"Authorization": f"Bearer {config.DEEPSEEK_API_KEY}"}
    payload = {"model": config.DEEPSEEK_MODEL, "messages": messages, "temperature": temperature}
    with httpx.Client(timeout=_TIMEOUT) as client:
        resp = client.post(url, headers=headers, json=payload)
        resp.raise_for_status()
        return resp.json()["choices"][0]["message"]["content"]


_REWRITE_PROMPT = (
    "你是检索预处理助手，负责判断用户最新问题是否依赖上文，并据此处理：\n"
    "1. 如果最新问题本身已经完整，或是一个新话题（即使很短，例如「年假」「病假」「实习生」），"
    "就原样返回，绝对不要把历史里的话题或词塞进去。\n"
    "2. 只有当最新问题明显依赖上文时——含指代词（它/这个/那/上面说的）、或是省略式追问"
    "（「那标准是多少」「那实习生呢」）——才用对话历史把它补全成一个独立、完整的问题。\n"
    "再从结果中抽取 1~3 个关键检索词（专有名词、编号、制度名等优先）。\n"
    "只输出 JSON：{\"standalone\": \"处理后的问题\", \"keywords\": [\"词1\", \"词2\"]}\n"
    "不要输出任何额外解释。"
)


def rewrite_and_extract(history: list[dict], question: str) -> dict:
    """返回 {"standalone": str, "keywords": [str, ...]}。失败时降级为原问题。"""
    convo = ""
    for turn in history[-6:]:
        role = "用户" if turn.get("role") == "user" else "助手"
        convo += f"{role}：{turn.get('content', '')}\n"
    user_msg = f"对话历史：\n{convo}\n用户最新问题：{question}"
    try:
        raw = _chat(
            [{"role": "system", "content": _REWRITE_PROMPT},
             {"role": "user", "content": user_msg}],
            temperature=0.0,
        )
        m = re.search(r"\{.*\}", raw, re.S)
        obj = json.loads(m.group(0) if m else raw)
        standalone = (obj.get("standalone") or "").strip() or question
        keywords = [k.strip() for k in (obj.get("keywords") or []) if k and k.strip()]
        return {"standalone": standalone, "keywords": keywords[:3]}
    except Exception:
        # 中转站异常或解析失败时不阻断主流程
        return {"standalone": question, "keywords": []}


_ANSWER_SYSTEM = (
    "你是公司内部 HR 制度问答助手。严格遵守以下规则：\n"
    "1. 只能依据【参考资料】中的内容回答，禁止使用资料之外的知识，禁止推测或编造。\n"
    "2. 如果参考资料不足以回答用户问题，必须如实说明「暂时没有这个问题的明确规定」，"
    "并建议咨询人力资源部，不要硬凑答案。\n"
    "3. 回答要简洁、准确、口语化，直接答要点。\n"
    "4. 不要在正文里编造来源；来源由系统单独展示。"
)


def build_context(items: list[dict]) -> str:
    blocks = []
    for i, it in enumerate(items, 1):
        blocks.append(
            f"[资料{i}]\n问题：{it['question']}\n答案：{it['answer']}\n"
            f"（分类：{it.get('category') or '-'}｜来源：{it.get('source_doc') or '-'}）"
        )
    return "\n\n".join(blocks)


def generate_answer_stream(question: str, items: list[dict]) -> Iterator[str]:
    """流式生成回答，逐段 yield 文本。"""
    context = build_context(items)
    user_msg = f"【参考资料】\n{context}\n\n【用户问题】\n{question}"
    url = f"{config.DEEPSEEK_BASE_URL}/chat/completions"
    headers = {"Authorization": f"Bearer {config.DEEPSEEK_API_KEY}"}
    payload = {
        "model": config.DEEPSEEK_MODEL,
        "messages": [
            {"role": "system", "content": _ANSWER_SYSTEM},
            {"role": "user", "content": user_msg},
        ],
        "temperature": 0.2,
        "stream": True,
    }
    with httpx.Client(timeout=_TIMEOUT) as client:
        with client.stream("POST", url, headers=headers, json=payload) as resp:
            resp.raise_for_status()
            for line in resp.iter_lines():
                if not line or not line.startswith("data:"):
                    continue
                data = line[len("data:"):].strip()
                if data == "[DONE]":
                    break
                try:
                    delta = json.loads(data)["choices"][0]["delta"]
                    piece = delta.get("content")
                    if piece:
                        yield piece
                except Exception:
                    continue
