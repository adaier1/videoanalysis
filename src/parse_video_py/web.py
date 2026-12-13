import base64
import dataclasses
import os
from pathlib import Path
from typing import Any, Dict, List

from fastapi import Body, Depends, FastAPI, Form, HTTPException, Query, Request, status
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from fastapi_mcp import FastApiMCP
from pydantic import BaseModel

from parse_video_py import (
    VideoSource,
    auth_store,
    cookie_store,
    event_log,
    history_store,
    key_store,
    parse_video_id,
    parse_video_share_url,
)
from parse_video_py.parser.base import BaseParser
from parse_video_py.utils import extract_url


def _get_templates_dir() -> str:
    # 模板已移入 src/parse_video_py/templates/，与 web.py 同级
    templates_dir = Path(__file__).parent / "templates"
    if templates_dir.is_dir():
        return str(templates_dir)
    raise FileNotFoundError("templates 目录未找到")


def _get_icons_dir() -> Path:
    """平台图标（站点 favicon 归一化后的 64px PNG），随包分发，无需联网。"""
    return Path(__file__).parent / "templates" / "icons"


app = FastAPI()

# MCP 只暴露解析能力：Cookie / 账号 / 日志等管理接口绝不能变成 AI 可调用的工具
MCP_TOOL_OPERATIONS = [
    "parse_share_url",
    "parse_video_id",
    "set_cookie",
]
MCP_KEY_HEADER = "x-api-key"

mcp = FastApiMCP(
    app,
    name="parse-video-py",
    description=(
        "多平台视频解析：传入分享链接或「平台 + 视频 ID」返回可下载的媒体直链；"
        "需要登录态时可用 set_cookie 写入平台 Cookie（只写不读）。"
    ),
    include_operations=MCP_TOOL_OPERATIONS,
    # ?key= 校验通过后由中间件注入 x-api-key，这里放行以便转发给内部解析接口
    headers=["authorization", MCP_KEY_HEADER],
)
mcp.mount_http()

templates = Jinja2Templates(directory=_get_templates_dir())

# 平台图标是公开的品牌资源，直接静态托管（带 ETag，浏览器可长期缓存）；缺目录时不阻塞启动
_icons_dir = _get_icons_dir()
if _icons_dir.is_dir():
    app.mount(
        "/assets/icons",
        StaticFiles(directory=str(_icons_dir), check_dir=False),
        name="platform-icons",
    )

event_log.load()
history_store.load()


SESSION_COOKIE = "pv_session"


def _session_user(request: Request) -> str | None:
    return auth_store.get_session_user(request.cookies.get(SESSION_COOKIE))


def _basic_user(request: Request) -> str | None:
    """兼容 API 客户端的 Basic Auth（凭据来自 auth_store，默认 admin/admin123）"""
    header = request.headers.get("Authorization", "")
    if not header.lower().startswith("basic "):
        return None
    try:
        decoded = base64.b64decode(header[6:]).decode("utf-8", errors="replace")
    except Exception:
        return None
    username, _, password = decoded.partition(":")
    if auth_store.verify_credentials(username, password):
        return username
    return None


def current_user(request: Request) -> str | None:
    return _session_user(request) or _basic_user(request)


def require_login(request: Request) -> str:
    user = current_user(request)
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="未登录或登录已过期",
            headers={"WWW-Authenticate": "Basic"},
        )
    return user


def require_web_session(request: Request) -> str:
    """密钥 / Cookie 内容只允许网页登录态（会话 Cookie）

    这几个接口会把 Key 或平台 Cookie 明文回给调用方。如果继续接受 Basic Auth，
    脚本拿账号密码就能直接拉走，「只能在网页控制端查看」就不成立，因此这里只认会话。
    """
    user = _session_user(request)
    if user is not None:
        return user
    if _basic_user(request) is not None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="该内容仅可在网页控制端（设置页）查看，请登录网页后操作",
        )
    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="未登录或登录已过期",
        headers={"WWW-Authenticate": "Basic"},
    )


_auth_dependency = [Depends(require_login)]
_key_owner_dependency = Depends(require_login)
_session_dependency = Depends(require_web_session)


def require_api_access(request: Request) -> str:
    """程序化访问鉴权：登录态 / Basic Auth / API Key（MCP、脚本）

    只用于「解析」与「写入平台 Cookie」两类接口。
    账号修改、日志、Cookie 读取等接口仍然只认 require_login，API Key 无法提权。
    """
    user = current_user(request)
    if user is not None:
        return user
    key = request.headers.get(MCP_KEY_HEADER) or request.query_params.get("key", "")
    owner = key_store.find_owner(key)
    if owner is not None:
        return owner
    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="未登录或 API Key 无效",
        headers={"WWW-Authenticate": "Basic"},
    )


_parse_dependency = Depends(require_api_access)
# Cookie 写入允许 API Key（MCP 的 set_cookie 工具），读取仍然不允许
_cookie_write_dependency = Depends(require_api_access)

# MCP 密钥统一以 mcp:<用户> 为 owner 存储，因此从 owner 就能区分调用来源
MCP_OWNER_PREFIX = "mcp:"


def _display_user(owner: str) -> str:
    """历史里展示真实账号，去掉 MCP 密钥的 owner 前缀"""
    if owner.startswith(MCP_OWNER_PREFIX):
        return owner.split(":", 1)[1]
    return owner


def _channel_of(request: Request, owner: str) -> str:
    """解析来源：登录态=网页；mcp: 密钥=AI 客户端；其余密钥/Basic=脚本 API"""
    if _session_user(request) is not None:
        return "web"
    if owner.startswith(MCP_OWNER_PREFIX):
        return "mcp"
    return "api"


def _record_history(**kwargs: Any) -> None:
    """历史只是附加信息：写失败也不能让已成功的解析变成错误响应"""
    try:
        history_store.add(**kwargs)
    except Exception:  # noqa: BLE001 - 有意吞掉，history_store 内部已做持久化兜底
        pass


@app.middleware("http")
async def mcp_key_guard(request: Request, call_next):
    """MCP 端点用 URL 参数 ?key= 认证，校验通过后把 Key 注入请求头

    注入的 x-api-key 会被 FastApiMCP 转发给内部解析接口，
    因此工具调用不需要客户端再额外配置请求头。
    """
    path = request.url.path.rstrip("/") or "/"
    if path != "/mcp":
        return await call_next(request)

    key = request.query_params.get("key", "")
    if key_store.find_owner(key) is None:
        event_log.record("parse", "bad", "MCP 调用被拒绝：密钥无效", "")
        return JSONResponse(
            status_code=status.HTTP_401_UNAUTHORIZED,
            content={
                "jsonrpc": "2.0",
                "id": None,
                "error": {
                    "code": -32001,
                    "message": "MCP 密钥无效：请在设置页重新复制完整 MCP 链接",
                },
            },
        )

    existing = {name.decode("latin-1").lower() for name, _ in request.scope["headers"]}
    if MCP_KEY_HEADER not in existing:
        request.scope["headers"] = [
            *request.scope["headers"],
            (MCP_KEY_HEADER.encode(), key.encode()),
        ]
    return await call_next(request)


@app.get("/", response_class=HTMLResponse)
async def read_item(request: Request):
    if current_user(request) is None:
        return RedirectResponse("/login", status_code=status.HTTP_302_FOUND)
    return templates.TemplateResponse(
        request=request,
        name="index.html",
        context={
            "title": "视频解析控制台 · parse-video-py",
        },
        headers={"Cache-Control": "no-store"},
    )


@app.get("/login", response_class=HTMLResponse)
async def login_page(request: Request):
    user = current_user(request)
    if user is not None:
        return RedirectResponse("/", status_code=status.HTTP_302_FOUND)
    return templates.TemplateResponse(
        request=request,
        name="login.html",
        context={"title": "登录 · parse-video-py", "error": ""},
        headers={"Cache-Control": "no-store"},
    )


@app.post("/login")
async def login_submit(
    request: Request,
    username: str = Form(...),
    password: str = Form(...),
):
    if not auth_store.verify_credentials(username, password):
        event_log.record("auth", "bad", "登录失败：用户名或密码不正确", username)
        return templates.TemplateResponse(
            request=request,
            name="login.html",
            context={"title": "登录 · parse-video-py", "error": "用户名或密码不正确"},
            status_code=status.HTTP_401_UNAUTHORIZED,
            headers={"Cache-Control": "no-store"},
        )
    event_log.record("auth", "ok", "登录成功", username)
    token = auth_store.create_session(username)
    response = RedirectResponse("/", status_code=status.HTTP_303_SEE_OTHER)
    response.set_cookie(
        SESSION_COOKIE,
        token,
        max_age=7 * 24 * 3600,
        httponly=True,
        samesite="lax",
        path="/",
    )
    return response


@app.post("/logout")
async def logout(request: Request):
    user = _session_user(request)
    auth_store.drop_session(request.cookies.get(SESSION_COOKIE, ""))
    if user:
        event_log.record("auth", "ok", "退出登录", user)
    response = RedirectResponse("/login", status_code=status.HTTP_303_SEE_OTHER)
    response.delete_cookie(SESSION_COOKIE, path="/")
    return response


@app.get("/healthz")
async def healthz():
    return {"status": "ok"}


@app.get(
    "/video/share/url/parse",
    operation_id="parse_share_url",
    summary="解析视频分享链接",
    description=(
        "传入抖音 / 快手 / 小红书 / B站 / 微博 等平台的分享链接（也支持整段分享文案），"
        "返回视频直链、封面、标题、作者以及图集图片地址。"
    ),
)
async def share_url_parse(
    request: Request,
    url: str = Query(..., description="分享链接，支持含链接的整段分享文案"),
    user: str = _parse_dependency,
):
    video_share_url = extract_url(url)
    if video_share_url is None:
        event_log.record("parse", "bad", f"未检测到有效的分享链接：{url}", user)
        return {
            "code": 400,
            "msg": "未检测到有效的分享链接",
        }

    try:
        video_info = await parse_video_share_url(video_share_url)
        event_log.record("parse", "ok", f"分享链接解析成功：{video_share_url}", user)
        _record_history(
            channel=_channel_of(request, user),
            mode="share",
            label=url,
            user=_display_user(user),
            data=dataclasses.asdict(video_info),
        )
        return {
            "code": 200,
            "msg": "解析成功",
            "data": dataclasses.asdict(video_info),
        }
    except Exception as err:
        event_log.record("parse", "bad", f"分享链接解析失败：{err}", user)
        return {
            "code": 500,
            "msg": str(err),
        }


@app.get(
    "/video/id/parse",
    operation_id="parse_video_id",
    summary="按平台 + 视频 ID 解析",
    description=(
        "传入平台标识（如 douyin、kuaishou、bilibili、redbook）与视频 ID，返回视频直链。"
        "部分平台不支持 ID 解析，小红书仅支持分享链接。"
    ),
)
async def video_id_parse(
    request: Request,
    source: VideoSource,
    video_id: str = Query(..., description="平台侧的视频 ID"),
    user: str = _parse_dependency,
):
    try:
        video_info = await parse_video_id(source, video_id)
        event_log.record(
            "parse", "ok", f"ID 解析成功：{source.value} / {video_id}", user
        )
        _record_history(
            channel=_channel_of(request, user),
            mode="id",
            label=video_id,
            user=_display_user(user),
            source=source.value,
            data=dataclasses.asdict(video_info),
        )
        return {
            "code": 200,
            "msg": "解析成功",
            "data": dataclasses.asdict(video_info),
        }
    except Exception as err:
        event_log.record(
            "parse", "bad", f"ID 解析失败：{source.value} / {video_id}：{err}", user
        )
        return {
            "code": 500,
            "msg": str(err),
        }


class ShortcutParseRequest(BaseModel):
    key: str
    url: str


# iOS 快捷指令标准提示文案：快捷指令在 success=false 时直接用 message 弹窗（Alert）。
# 文案与媒体类型无关（视频/图集共用），客户端场景（无法连接服务器、下载失败、
# 服务器任务失败）由快捷指令自身的失败分支弹出同类文案，
# 见 docs/knowledge/03_core_flows.md 的映射表。
SHORTCUT_ALERT_MESSAGES = {
    "success": "已获取下载地址",
    "invalid_url": "链接无效，请检查分享内容",
    "parse_failed": "解析失败，可能暂不支持该平台",
    "invalid_key": "API Key 无效，请重新配置",
}


def _shortcut_error(code: int, error_type: str, detail: str = "") -> dict:
    response = {
        "code": code,
        "success": False,
        "error_type": error_type,
        "message": SHORTCUT_ALERT_MESSAGES[error_type],
    }
    if detail:
        response["detail"] = detail
    return response


async def _shortcut_parse(key: str, url: str) -> dict:
    owner = key_store.find_owner(key)
    if owner is None:
        event_log.record("parse", "bad", "快捷指令解析失败：API Key 无效", "")
        return _shortcut_error(401, "invalid_key")

    share_url = extract_url(url)
    if share_url is None:
        event_log.record(
            "parse", "bad", f"快捷指令解析失败：未检测到有效的分享链接：{url}", owner
        )
        return _shortcut_error(400, "invalid_url")

    try:
        video_info = await parse_video_share_url(share_url)
    except Exception as err:
        event_log.record("parse", "bad", f"快捷指令解析失败：{err}", owner)
        return _shortcut_error(400, "parse_failed", str(err))

    images = [img for img in (video_info.images or []) if img.url]
    download_url = video_info.video_url or (images[0].url if images else "")
    if not download_url:
        event_log.record(
            "parse", "bad", f"快捷指令解析失败：无可用媒体地址：{share_url}", owner
        )
        return _shortcut_error(400, "parse_failed", "解析成功但没有可用的下载地址")

    event_log.record("parse", "ok", f"快捷指令解析成功：{share_url}", owner)
    _record_history(
        channel="shortcut",
        mode="share",
        label=share_url,
        user=_display_user(owner),
        data=dataclasses.asdict(video_info),
    )

    headers = dict(video_info.headers or {})
    headers.setdefault("User-Agent", BaseParser.random_user_agent())

    response = {
        "code": 200,
        "success": True,
        "error_type": "success",
        "media_type": "video" if video_info.video_url else "image",
        "title": video_info.title,
        "download_url": download_url,
        "message": SHORTCUT_ALERT_MESSAGES["success"],
        "headers": headers,
    }
    if images:
        response["images"] = [
            {"url": img.url, "live_photo_url": img.live_photo_url} for img in images
        ]
    if video_info.cover_url:
        response["cover_url"] = video_info.cover_url
    return response


@app.post("/api/shortcut/parse")
async def shortcut_parse(payload: ShortcutParseRequest):
    return await _shortcut_parse(payload.key, payload.url)


@app.get("/api/shortcut/parse")
async def shortcut_parse_get(key: str, url: str):
    return await _shortcut_parse(key, url)


@app.get("/api/shortcut/key")
async def get_shortcut_key(owner: str = _session_dependency):
    key = key_store.get_or_create_key(owner)
    return {
        "code": 200,
        "msg": "ok",
        "data": {"owner": owner, "key": key},
    }


@app.post("/api/shortcut/key/reset")
async def reset_shortcut_key(owner: str = _session_dependency):
    key = key_store.reset_key(owner)
    return {
        "code": 200,
        "msg": "ok",
        "data": {"owner": owner, "key": key},
    }


def _public_base(request: Request) -> str:
    """MCP 完整链接的对外地址：优先环境变量，其次按请求头推断（兼容反向代理）"""
    env = os.getenv("PARSE_VIDEO_PUBLIC_BASE_URL", "").strip().rstrip("/")
    if env:
        return env

    proto = request.headers.get("x-forwarded-proto", request.url.scheme)
    host = request.headers.get("x-forwarded-host") or request.headers.get("host")
    if not host:
        host = request.url.netloc
    return f"{proto.split(',')[0].strip()}://{host.split(',')[0].strip()}"


def _mcp_payload(request: Request, user: str) -> dict:
    key = key_store.get_or_create_key(f"mcp:{user}")
    url = f"{_public_base(request)}/mcp?key={key}"
    return {
        "url": url,
        "key": key,
        "tools": list(MCP_TOOL_OPERATIONS),
        "config": {
            "mcpServers": {
                "parse-video": {
                    "command": "npx",
                    "args": ["-y", "mcp-remote", url],
                }
            }
        },
    }


@app.get("/api/mcp/config")
async def get_mcp_config(request: Request, user: str = _session_dependency):
    return {"code": 200, "msg": "ok", "data": _mcp_payload(request, user)}


@app.post("/api/mcp/key/reset")
async def reset_mcp_key(request: Request, user: str = _session_dependency):
    key_store.reset_key(f"mcp:{user}")
    event_log.record("settings", "ok", "已重置 MCP 密钥", user)
    return {"code": 200, "msg": "MCP 密钥已重置", "data": _mcp_payload(request, user)}


class CredentialsRequest(BaseModel):
    username: str
    password: str


@app.get("/api/settings/credentials", dependencies=_auth_dependency)
async def get_credentials():
    username, _ = auth_store.load_credentials()
    return {
        "code": 200,
        "msg": "ok",
        "data": {"username": username},
    }


@app.post("/api/settings/credentials", dependencies=_auth_dependency)
async def set_credentials(payload: CredentialsRequest):
    username = payload.username.strip()
    password = payload.password
    if not username or not password:
        return {
            "code": 400,
            "msg": "账号名称和密码不能为空",
        }

    auth_store.save_credentials(username, password)
    # 凭据变更后所有会话立即失效，需要重新登录
    auth_store.clear_sessions()
    event_log.record("settings", "ok", "账号名称或密码已修改", username)
    return {
        "code": 200,
        "msg": "账号已更新，请重新登录",
        "data": {"username": username, "relogin_required": True},
    }


MAX_COOKIE_LEN = 8000
VALID_COOKIE_SOURCES = {source.value for source in VideoSource}


@app.get("/api/settings/cookies", dependencies=[_session_dependency])
async def get_cookies():
    """Cookie 内容只允许网页登录态读取

    浏览器里 Basic Auth 是隐式携带的（同域请求会复用账号密码），一旦放开 Basic，
    等于任何知道账号密码的脚本都能把 Cookie 全部拉走，所以这里只认会话 Cookie。
    """
    return {
        "code": 200,
        "msg": "ok",
        "data": {"cookies": cookie_store.list_cookies()},
    }


@app.post(
    "/api/settings/cookies",
    operation_id="set_cookie",
    summary="保存或清除某个平台的 Cookie",
    description=(
        "把某个平台的整串 Cookie 写入服务端，后续解析该平台时自动携带，可提升成功率与清晰度。"
        "source 取平台标识（douyin / kuaishou / redbook / bilibili / weibo / qqvideo 等）；"
        "cookie 传整串 Cookie 字符串（形如 a1=xxx; web_session=yyy），传空字符串表示清除该平台 Cookie。"
    ),
)
async def set_cookie(
    source: str = Body(..., description="平台标识，取值同 VideoSource，例如 redbook"),
    cookie: str = Body(..., description="整串 Cookie；传空字符串表示清除该平台"),
    user: str = _cookie_write_dependency,
):
    source = source.strip().lower()
    cookie = cookie.strip()
    if source not in VALID_COOKIE_SOURCES:
        return {"code": 400, "msg": "无效的平台来源"}
    if len(cookie) > MAX_COOKIE_LEN:
        return {"code": 400, "msg": f"Cookie 长度不能超过 {MAX_COOKIE_LEN} 个字符"}
    if not cookie:
        if not cookie_store.delete_cookie(source):
            return {"code": 400, "msg": "该平台没有已保存的 Cookie"}
        event_log.record("settings", "ok", f"已清除 {source} 的 Cookie", user)
        return {"code": 200, "msg": "Cookie 已清除", "data": {"source": source}}

    cookie_store.set_cookie(source, cookie)
    event_log.record("settings", "ok", f"已保存 {source} 的 Cookie", user)
    # 只回执平台与长度，不回显 Cookie 内容
    return {
        "code": 200,
        "msg": "Cookie 已保存",
        "data": {"source": source, "length": len(cookie)},
    }


@app.get("/api/events")
async def get_events(limit: int = 200, user: str = _key_owner_dependency):
    limit = max(1, min(limit, event_log.MAX_EVENTS))
    return {
        "code": 200,
        "msg": "ok",
        "data": {"events": event_log.list_events(limit)},
    }


class EventRequest(BaseModel):
    message: str


# 前端本地校验失败（请求未发出）也记入日志；服务端固定 parse/bad 并限长，防止任意写入
MAX_EVENT_MESSAGE_LEN = 500


@app.post("/api/events")
async def post_event(payload: EventRequest, user: str = _key_owner_dependency):
    message = payload.message.strip()[:MAX_EVENT_MESSAGE_LEN]
    if not message:
        return {
            "code": 400,
            "msg": "日志内容不能为空",
        }
    entry = event_log.record("parse", "bad", message, user)
    return {
        "code": 200,
        "msg": "ok",
        "data": {"event": entry},
    }


@app.get("/api/history")
async def get_history(
    limit: int = history_store.MAX_ENTRIES, user: str = _key_owner_dependency
):
    return {
        "code": 200,
        "msg": "ok",
        "data": {"entries": history_store.list_entries(limit)},
    }


class HistoryImportRequest(BaseModel):
    entries: List[Dict[str, Any]]


@app.post("/api/history/import")
async def import_history(
    payload: HistoryImportRequest, user: str = _key_owner_dependency
):
    """一次性迁移：把旧版浏览器 localStorage 里的历史并入服务端"""
    added = history_store.import_entries(payload.entries)
    if added:
        event_log.record("settings", "ok", f"已迁移本地解析历史 {added} 条", user)
    return {
        "code": 200,
        "msg": "ok",
        "data": {"imported": added, "entries": history_store.list_entries()},
    }


@app.post("/api/history/clear")
async def clear_history(user: str = _key_owner_dependency):
    removed = history_store.clear()
    event_log.record("settings", "ok", f"已清空解析历史（{removed} 条）", user)
    return {
        "code": 200,
        "msg": "解析历史已清空",
        "data": {"removed": removed},
    }


mcp.setup_server()
