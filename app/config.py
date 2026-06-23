"""集中读取环境变量配置。"""
import os
from dotenv import load_dotenv

load_dotenv()


def _get(key: str, default: str = "") -> str:
    # 自动清掉复制粘贴常带进来的首尾空白 / Tab / 换行，避免 URL、模型名等被污染
    return os.environ.get(key, default).strip()


# ---- 数据库 ----
DATABASE_URL = _get("DATABASE_URL")

# ---- SiliconFlow ----
SILICONFLOW_API_KEY = _get("SILICONFLOW_API_KEY")
SILICONFLOW_BASE_URL = _get("SILICONFLOW_BASE_URL", "https://api.siliconflow.cn/v1").rstrip("/")
EMBED_MODEL = _get("EMBED_MODEL", "BAAI/bge-m3")
RERANK_MODEL = _get("RERANK_MODEL", "BAAI/bge-reranker-v2-m3")
EMBED_DIM = int(_get("EMBED_DIM", "1024"))

# ---- DeepSeek（中转站，OpenAI 兼容）----
DEEPSEEK_API_KEY = _get("DEEPSEEK_API_KEY")
DEEPSEEK_BASE_URL = _get("DEEPSEEK_BASE_URL").rstrip("/")
DEEPSEEK_MODEL = _get("DEEPSEEK_MODEL", "deepseek-chat")

# ---- 登录 ----
USER_PASSWORD = _get("USER_PASSWORD", "user")
ADMIN_PASSWORD = _get("ADMIN_PASSWORD", "admin")
SESSION_SECRET = _get("SESSION_SECRET", "dev-secret-change-me")

# ---- 检索参数 ----
VECTOR_TOPK = int(_get("VECTOR_TOPK", "20"))
FINAL_TOPK = int(_get("FINAL_TOPK", "5"))
RERANK_THRESHOLD = float(_get("RERANK_THRESHOLD", "0.35"))
# 来源文档显示过滤：只展示重排分 ≥ 最高分×该比例 的来源（仅影响展示，不影响检索）
SOURCE_SCORE_RATIO = float(_get("SOURCE_SCORE_RATIO", "0.5"))

# ---- PDF 托管目录 ----
PDF_DIR = _get("PDF_DIR", "docs")
