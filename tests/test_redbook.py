import json

import httpx
import pytest

from parse_video_py import cookie_store
from parse_video_py.parser.base import VideoSource
from parse_video_py.parser.redbook import RedBook

NOTE_ID = "66b0a1b2000000001f02c345"
SHARE_URL = f"https://www.xiaohongshu.com/explore/{NOTE_ID}"


def _page(state: dict) -> str:
    return (
        "<html><head></head><body><script>window.__INITIAL_STATE__="
        + json.dumps(state, ensure_ascii=False)
        + "</script></body></html>"
    )


def _patch_client(monkeypatch, handler):
    """让解析器使用 MockTransport 客户端，不发起真实网络请求"""

    def factory(**kwargs):
        kwargs.pop("proxy", None)
        return httpx.AsyncClient(
            transport=httpx.MockTransport(handler), follow_redirects=True
        )

    monkeypatch.setattr("parse_video_py.parser.redbook.create_async_client", factory)


def _responder(payload: dict, redirect_to: str | None = None):
    """首次请求 302 到 redirect_to，落地页返回 payload（模拟登录墙 / 风控页跳转）"""

    def handler(request: httpx.Request) -> httpx.Response:
        if redirect_to and str(request.url) != redirect_to:
            return httpx.Response(302, headers={"location": redirect_to})
        return httpx.Response(200, text=_page(payload), request=request)

    return handler


def _note_state(note: dict | None, note_id: str = NOTE_ID) -> dict:
    state = {"global": {}}
    if note is not None:
        state["note"] = {
            "currentNoteId": note_id,
            "noteDetailMap": (
                {note_id: {"note": note}} if note_id != "undefined" else {}
            ),
        }
    return state


class TestRedBookBlockedPage:
    """被登录墙 / 风控页拦截时，必须给出可读原因，而不是 KeyError('note')"""

    @pytest.mark.asyncio
    async def test_redirect_to_login(self, monkeypatch):
        _patch_client(
            monkeypatch,
            _responder(
                {"global": {}},
                redirect_to="https://www.xiaohongshu.com/login?redirectPath=x",
            ),
        )
        parser = RedBook(VideoSource.RedBook)
        with pytest.raises(RuntimeError) as err:
            await parser.parse_share_url(SHARE_URL)
        assert "登录" in str(err.value)
        assert "Cookie" in str(err.value)

    @pytest.mark.asyncio
    async def test_redirect_to_404(self, monkeypatch):
        _patch_client(
            monkeypatch,
            _responder(
                {"global": {}},
                redirect_to=(
                    "https://www.xiaohongshu.com/404?source=/404/sec_x"
                    "&error_code=300031&error_msg=x"
                ),
            ),
        )
        parser = RedBook(VideoSource.RedBook)
        with pytest.raises(RuntimeError) as err:
            await parser.parse_share_url(SHARE_URL)
        assert "无法浏览" in str(err.value)

    @pytest.mark.asyncio
    async def test_missing_note_node(self, monkeypatch):
        _patch_client(monkeypatch, _responder({"global": {}, "user": {}}))
        parser = RedBook(VideoSource.RedBook)
        with pytest.raises(RuntimeError) as err:
            await parser.parse_share_url(SHARE_URL)
        assert "note 节点" in str(err.value)
        assert "Cookie" in str(err.value)

    @pytest.mark.asyncio
    async def test_note_id_undefined(self, monkeypatch):
        _patch_client(
            monkeypatch,
            _responder(
                {
                    "note": {
                        "currentNoteId": "undefined",
                        "noteDetailMap": {},
                    }
                }
            ),
        )
        parser = RedBook(VideoSource.RedBook)
        with pytest.raises(RuntimeError) as err:
            await parser.parse_share_url(SHARE_URL)
        assert "笔记 ID" in str(err.value)

    @pytest.mark.asyncio
    async def test_note_detail_missing(self, monkeypatch):
        _patch_client(
            monkeypatch,
            _responder({"note": {"currentNoteId": NOTE_ID, "noteDetailMap": {}}}),
        )
        parser = RedBook(VideoSource.RedBook)
        with pytest.raises(RuntimeError) as err:
            await parser.parse_share_url(SHARE_URL)
        assert "笔记详情" in str(err.value)

    @pytest.mark.asyncio
    async def test_initial_state_missing(self, monkeypatch):
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, text="<html><body>验证中心</body></html>")

        _patch_client(monkeypatch, handler)
        parser = RedBook(VideoSource.RedBook)
        with pytest.raises(RuntimeError) as err:
            await parser.parse_share_url(SHARE_URL)
        assert "__INITIAL_STATE__" in str(err.value)


class TestRedBookParseSuccess:
    """正常笔记（视频 / 图集）解析"""

    @pytest.mark.asyncio
    async def test_video_note(self, monkeypatch):
        note = {
            "title": "测试视频笔记",
            "imageList": [{"urlDefault": "https://sns-img.xhscdn.com/cover.jpg"}],
            "video": {
                "media": {"stream": {"h264": [{"masterUrl": "https://v/x.mp4"}]}}
            },
            "user": {"userId": "u1", "nickname": "作者", "avatar": "https://a.jpg"},
        }
        _patch_client(monkeypatch, _responder(_note_state(note)))
        info = await RedBook(VideoSource.RedBook).parse_share_url(SHARE_URL)
        assert info.video_url == "https://v/x.mp4"
        assert info.title == "测试视频笔记"
        assert info.cover_url == "https://sns-img.xhscdn.com/cover.jpg"
        assert info.author.uid == "u1"
        assert info.author.name == "作者"
        assert info.images == []

    @pytest.mark.asyncio
    async def test_image_note_rewrites_domain(self, monkeypatch):
        note = {
            "title": "测试图集",
            "imageList": [
                {
                    "urlDefault": (
                        "https://sns-webpic-qc.xhscdn.com/202408/"
                        "notes_pre_post/1040g2t3abc!nd_dft_wlteh_webp_3"
                    )
                },
                {
                    "urlDefault": "https://sns-img.xhscdn.com/other.jpg",
                    "livePhoto": True,
                    "stream": {"h264": [{"masterUrl": "https://v/live.mp4"}]},
                },
            ],
            "user": {"userId": "u2", "nickname": "作者2", "avatar": "https://a2.jpg"},
        }
        _patch_client(monkeypatch, _responder(_note_state(note)))
        info = await RedBook(VideoSource.RedBook).parse_share_url(SHARE_URL)
        assert info.video_url == ""
        assert len(info.images) == 2
        assert info.images[0].url.startswith(
            "https://ci.xiaohongshu.com/notes_pre_post/"
        )
        # 原链接不含 notes_pre_post，保持原域名
        assert info.images[1].url == "https://sns-img.xhscdn.com/other.jpg"
        assert info.images[1].live_photo_url == "https://v/live.mp4"
        assert info.headers["Referer"] == "https://www.xiaohongshu.com/"

    @pytest.mark.asyncio
    async def test_saved_cookie_is_sent(self, monkeypatch):
        note = {
            "title": "t",
            "imageList": [{"urlDefault": "https://sns-img.xhscdn.com/c.jpg"}],
            "user": {},
        }
        seen = {}

        def handler(request: httpx.Request) -> httpx.Response:
            seen["cookie"] = request.headers.get("cookie")
            seen["ua"] = request.headers.get("user-agent")
            return httpx.Response(200, text=_page(_note_state(note)), request=request)

        _patch_client(monkeypatch, handler)
        cookie_store.set_cookie("redbook", "a1=test; web_session=abc")
        await RedBook(VideoSource.RedBook).parse_share_url(SHARE_URL)
        assert seen["cookie"] == "a1=test; web_session=abc"
        assert "Windows NT 10.0" in seen["ua"]
