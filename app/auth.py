"""极简两级口令登录：普通用户访问聊天页，管理员访问后台。"""
from fastapi import Request, HTTPException
from starlette.responses import RedirectResponse

from . import config


def check_password(pw: str) -> str | None:
    """返回角色 'admin' / 'user'，错误返回 None。管理员口令权限更高。"""
    if pw and pw == config.ADMIN_PASSWORD:
        return "admin"
    if pw and pw == config.USER_PASSWORD:
        return "user"
    return None


def current_role(request: Request) -> str | None:
    return request.session.get("role")


def require_user(request: Request):
    """聊天页/问答接口：登录即可。"""
    role = current_role(request)
    if role not in ("user", "admin"):
        raise HTTPException(status_code=401, detail="未登录")
    return role


def require_admin(request: Request):
    if current_role(request) != "admin":
        raise HTTPException(status_code=403, detail="需要管理员权限")
    return "admin"


def redirect_login() -> RedirectResponse:
    return RedirectResponse(url="/login", status_code=302)
