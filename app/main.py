"""FastAPI 入口：聊天问答（流式）+ 登录 + 管理后台 + 未命中收集 + PDF 托管。"""
import pathlib

from fastapi import FastAPI, Request, Depends, HTTPException, Form, UploadFile, File
from fastapi.responses import StreamingResponse, HTMLResponse, RedirectResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.middleware.sessions import SessionMiddleware
from starlette.concurrency import run_in_threadpool
from pydantic import BaseModel

from . import config, auth, store, retrieval, llm, importer, stats, pdfs, documents
from .db import init_db
from .sources import build_sources, filter_relevant, sse

BASE = pathlib.Path(__file__).parent
WEB = BASE.parent / "web"

app = FastAPI(title="HR 智能问答")
app.add_middleware(SessionMiddleware, secret_key=config.SESSION_SECRET, max_age=7 * 24 * 3600)

# 源 PDF 静态托管：确保目录存在再挂载（上传的 PDF 存这里，链接从 /docs/ 访问）
_pdf_dir = pathlib.Path(config.PDF_DIR)
_pdf_dir.mkdir(parents=True, exist_ok=True)
app.mount("/docs", StaticFiles(directory=str(_pdf_dir)), name="docs")


@app.on_event("startup")
def _startup():
    init_db()


def _html(name: str) -> str:
    return (WEB / name).read_text(encoding="utf-8")


_NO_CACHE = {"Cache-Control": "no-store, max-age=0"}


def _page(name: str) -> HTMLResponse:
    return HTMLResponse(_html(name), headers=_NO_CACHE)


# ---------------- 登录 ----------------

@app.get("/login", response_class=HTMLResponse)
def login_page():
    return _html("login.html")


@app.post("/login")
def login(request: Request, password: str = Form(...)):
    role = auth.check_password(password)
    if not role:
        return RedirectResponse(url="/login?error=1", status_code=302)
    request.session["role"] = role
    dest = "/admin" if role == "admin" else "/"
    return RedirectResponse(url=dest, status_code=302)


@app.get("/logout")
def logout(request: Request):
    request.session.clear()
    return RedirectResponse(url="/login", status_code=302)


# ---------------- 聊天页 ----------------

@app.get("/", response_class=HTMLResponse)
def chat_page(request: Request):
    if auth.current_role(request) not in ("user", "admin"):
        return auth.redirect_login()
    return _page("chat.html")


class ChatIn(BaseModel):
    question: str
    history: list[dict] = []


@app.post("/chat")
def chat(request: Request, body: ChatIn, _=Depends(auth.require_user)):
    question = (body.question or "").strip()
    if not question:
        raise HTTPException(400, "问题不能为空")
    history = body.history or []

    def event_stream():
        # ① 改写 + 抽关键词
        pre = llm.rewrite_and_extract(history, question)
        standalone, keywords = pre["standalone"], pre["keywords"]
        # ② 双查询检索（原始问题+改写问题）→ 合并 → 重排取最高 → 阈值兜底
        result = retrieval.retrieve(question, standalone, keywords)
        top_cat = (result["items"][0].get("category") if result["items"] else "") or ""
        # 记录本次提问（命中率统计用），拿到 query_id 供反馈关联
        query_id = store.log_query(question, standalone, result["answerable"],
                                   result["top_score"], top_cat)

        if not result["answerable"]:
            msg = "抱歉，这个问题我暂时没有找到明确的制度规定，建议直接咨询人力资源部。"
            store.log_miss(question, standalone, result["top_score"], "miss", msg)
            yield sse({"type": "refused", "text": msg, "top_score": result["top_score"]})
            yield sse({"type": "done", "answerable": False, "query_id": query_id})
            return

        # ③ 流式生成（基于命中的标准答，禁编造）
        try:
            for piece in llm.generate_answer_stream(standalone, result["items"]):
                yield sse({"type": "token", "text": piece})
        except Exception as e:  # noqa: BLE001
            import traceback
            traceback.print_exc()
            yield sse({"type": "refused",
                       "text": "生成回答时服务出错了，请稍后再试或联系管理员（可能是大模型接口配置/网络问题）。"})
            yield sse({"type": "done", "answerable": False})
            return
        # ④ 来源文档（按重排分过滤掉陪跑候选，只显示真正相关的来源）
        src_items = filter_relevant(result["items"], config.SOURCE_SCORE_RATIO)
        yield sse({"type": "sources", "items": build_sources(src_items)})
        yield sse({"type": "done", "answerable": True, "query_id": query_id,
                   "top_score": result["top_score"], "rewritten": standalone})

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


class FeedbackIn(BaseModel):
    question: str
    rewritten: str = ""
    answered: str = ""
    vote: str               # up / down
    query_id: int | None = None


@app.post("/feedback")
def feedback(body: FeedbackIn, _=Depends(auth.require_user)):
    if body.query_id:
        store.set_query_vote(body.query_id, body.vote)
    if body.vote == "down":
        store.log_miss(body.question, body.rewritten or body.question, 0.0,
                       "downvote", body.answered)
    return {"ok": True}


# ---------------- 管理后台 ----------------

@app.get("/admin", response_class=HTMLResponse)
def admin_page(request: Request):
    if auth.current_role(request) != "admin":
        return auth.redirect_login()
    return _page("admin.html")


class GroupIn(BaseModel):
    questions: list[str]
    answer: str
    category: str = ""
    tags: str = ""
    permission: str = "公开"
    source_doc: str = ""
    version: str = ""
    department: str = ""


@app.get("/api/admin/qa")
def api_list_qa(search: str = "", _=Depends(auth.require_admin)):
    return {"items": store.list_groups(search)}


@app.get("/api/admin/qa/{group_id}")
def api_get_qa(group_id: int, _=Depends(auth.require_admin)):
    g = store.get_group(group_id)
    if not g:
        raise HTTPException(404, "问答不存在")
    return g


@app.post("/api/admin/qa")
def api_create_qa(body: GroupIn, _=Depends(auth.require_admin)):
    try:
        gid = store.create_group(body.model_dump())
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"group_id": gid}


@app.put("/api/admin/qa/{group_id}")
def api_update_qa(group_id: int, body: GroupIn, _=Depends(auth.require_admin)):
    try:
        store.update_group(group_id, body.model_dump())
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"ok": True}


@app.delete("/api/admin/qa/{group_id}")
def api_delete_qa(group_id: int, _=Depends(auth.require_admin)):
    store.delete_group(group_id)
    return {"ok": True}


@app.get("/api/admin/misses")
def api_list_misses(status: str = "open", _=Depends(auth.require_admin)):
    return {"items": store.list_misses(status)}


@app.post("/api/admin/misses/{miss_id}/status")
def api_set_miss_status(miss_id: int, status: str = "resolved", resolution: str = "",
                        group_id: int | None = None, note: str = "",
                        _=Depends(auth.require_admin)):
    store.set_miss_status(miss_id, status, resolution or None, group_id, note or None)
    return {"ok": True}


# ---------------- 数据导入（上传 → 校验 → 后台导入） ----------------

@app.post("/api/admin/import/validate")
async def api_import_validate(files: list[UploadFile] = File(...), _=Depends(auth.require_admin)):
    payload = [(f.filename, await f.read()) for f in files]
    if not payload:
        raise HTTPException(400, "未选择文件")
    report = await run_in_threadpool(importer.validate, payload)
    return report


class CommitIn(BaseModel):
    upload_id: str
    mode: str = "append"   # append / replace


@app.post("/api/admin/import/commit")
def api_import_commit(body: CommitIn, _=Depends(auth.require_admin)):
    try:
        job_id = importer.commit(body.upload_id, body.mode)
    except KeyError:
        raise HTTPException(400, "上传已过期，请重新上传校验")
    return {"job_id": job_id}


@app.get("/api/admin/import/status/{job_id}")
def api_import_status(job_id: str, _=Depends(auth.require_admin)):
    job = importer.JOBS.get(job_id)
    if not job:
        raise HTTPException(404, "任务不存在")
    return job


# ---------------- 数据统计 ----------------

@app.get("/api/admin/stats")
def api_stats(days: int = 30, _=Depends(auth.require_admin)):
    return stats.dashboard(days)


@app.post("/api/admin/stats/purge")
def api_stats_purge(days: int = 90, _=Depends(auth.require_admin)):
    deleted = stats.purge(days)
    return {"deleted": deleted}


@app.get("/api/admin/export/queries")
def api_export_queries(days: int = 0, answerable: str = "all", _=Depends(auth.require_admin)):
    data = stats.export_queries(days, answerable)
    return Response(
        content=data,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="eval_queries.csv"'},
    )


# ---------------- 源 PDF 补全管理 ----------------

@app.get("/api/admin/pdfs")
def api_pdfs(_=Depends(auth.require_admin)):
    return pdfs.list_status()


@app.post("/api/admin/pdfs/upload")
async def api_pdf_upload(name: str = Form(...), file: UploadFile = File(...),
                         _=Depends(auth.require_admin)):
    data = await file.read()
    try:
        saved = await run_in_threadpool(pdfs.save_pdf, name, data)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"saved": saved}


@app.post("/api/admin/pdfs/bulk")
async def api_pdf_bulk(files: list[UploadFile] = File(...), _=Depends(auth.require_admin)):
    payload = [(f.filename, await f.read()) for f in files]
    return await run_in_threadpool(pdfs.bulk_upload, payload)


@app.delete("/api/admin/pdfs")
def api_pdf_delete(name: str, _=Depends(auth.require_admin)):
    pdfs.delete_pdf(name)
    return {"ok": True}


# ---------------- 文档生命周期管理 ----------------

@app.get("/api/admin/documents")
def api_documents(_=Depends(auth.require_admin)):
    return {"items": documents.list_documents()}


@app.get("/api/admin/documents/impact")
def api_doc_impact(filename: str, _=Depends(auth.require_admin)):
    return documents.impact(filename)


class DocActionIn(BaseModel):
    filename: str
    action: str   # disable / enable / discard


@app.post("/api/admin/documents/action")
def api_doc_action(body: DocActionIn, _=Depends(auth.require_admin)):
    if body.action == "disable":
        return documents.disable(body.filename)
    if body.action == "enable":
        return documents.enable(body.filename)
    if body.action == "discard":
        return documents.discard(body.filename)
    raise HTTPException(400, "未知操作")


@app.get("/healthz")
def healthz():
    return JSONResponse({"status": "ok"})
