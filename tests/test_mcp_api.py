from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient

from parse_video_py import key_store
from parse_video_py.parser.base import VideoInfo
from parse_video_py.web import app, mcp


@pytest.fixture()
def client():
    """MCP 的会话管理器随应用 lifespan 启动，必须用 with 进入 TestClient"""
    with TestClient(app) as c:
        yield c


INIT = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2024-11-05",
        "capabilities": {},
        "clientInfo": {"name": "pytest", "version": "0"},
    },
}
MCP_HEADERS = {"Accept": "application/json, text/event-stream"}


def _mcp_key() -> str:
    return key_store.get_or_create_key("mcp:admin")


class TestMcpAuth:
    """MCP 端点必须用 ?key= 认证，不能裸奔"""

    def test_without_key_returns_401(self, client):
        res = client.post("/mcp", json=INIT, headers=MCP_HEADERS)
        assert res.status_code == 401
        assert res.json()["error"]["code"] == -32001

    def test_with_wrong_key_returns_401(self, client):
        res = client.post("/mcp?key=not-a-real-key", json=INIT, headers=MCP_HEADERS)
        assert res.status_code == 401

    def test_initialize_with_key(self, client):
        res = client.post(f"/mcp?key={_mcp_key()}", json=INIT, headers=MCP_HEADERS)
        assert res.status_code == 200
        assert res.headers.get("mcp-session-id")
        assert res.json()["result"]["serverInfo"]["name"] == "parse-video-py"


class TestMcpTools:
    """工具白名单：解析 2 个 + 写入 Cookie 1 个，管理接口不能变成工具

    这里断言 `mcp.tools`（服务端最终对外暴露的工具集合）而不是走 tools/list 请求：
    FastApiMCP 的会话管理器按「单个事件循环」启动，TestClient 每个请求换新 loop，
    第二个 MCP 请求必然报 Task group not initialized。传输层已在容器里用
    scratch/probe_mcp.py 实测过（initialize → tools/list → tools/call 全程通过）。
    """

    def test_exposed_tools_are_exactly_allowlisted(self, client):
        names = [tool.name for tool in mcp.tools]
        assert names == ["parse_share_url", "parse_video_id", "set_cookie"]

    def test_no_admin_tool_leaked(self, client):
        names = {tool.name for tool in mcp.tools}
        for forbidden in (
            "set_credentials",
            "get_cookies",
            "get_events",
            "reset_shortcut_key",
            "reset_mcp_key",
        ):
            assert forbidden not in names


class TestApiKeyScope:
    """API Key：可解析、可写 Cookie，但不能读 Cookie / 改账号 / 看日志"""

    def test_admin_api_rejects_api_key(self, client):
        res = client.get("/api/settings/cookies", headers={"x-api-key": _mcp_key()})
        assert res.status_code == 401

    def test_credentials_api_rejects_api_key(self, client):
        res = client.post(
            "/api/settings/credentials",
            json={"username": "x", "password": "y"},
            headers={"x-api-key": _mcp_key()},
        )
        assert res.status_code == 401

    def test_cookie_write_accepts_api_key(self, client):
        res = client.post(
            "/api/settings/cookies",
            json={"source": "redbook", "cookie": "a1=test; web_session=abc"},
            headers={"x-api-key": _mcp_key()},
        )
        assert res.status_code == 200
        assert res.json()["code"] == 200
        # 只回执平台与长度，不回显 Cookie 内容
        assert res.json()["data"] == {"source": "redbook", "length": 24}

    def test_parse_api_accepts_api_key(self, client):
        info = VideoInfo(
            video_url="https://example.com/v.mp4",
            cover_url="https://example.com/c.jpg",
            title="t",
        )
        with patch(
            "parse_video_py.web.parse_video_share_url", AsyncMock(return_value=info)
        ):
            res = client.get(
                "/video/share/url/parse",
                params={"key": _mcp_key(), "url": "https://v.douyin.com/abc"},
            )
        assert res.status_code == 200
        assert res.json()["code"] == 200
        assert res.json()["data"]["video_url"] == "https://example.com/v.mp4"

    def test_parse_api_rejects_without_credentials(self, client):
        res = client.get(
            "/video/share/url/parse", params={"url": "https://v.douyin.com/abc"}
        )
        assert res.status_code == 401


class TestMcpConfigEndpoint:
    """设置页要拿到完整链接与客户端配置；密钥只允许网页会话读取"""

    def _login(self, client):
        res = client.post(
            "/login",
            data={"username": "admin", "password": "admin123"},
            follow_redirects=False,
        )
        assert res.status_code == 303
        return client

    def test_config_requires_login(self, client):
        res = client.get("/api/mcp/config")
        assert res.status_code == 401

    def test_config_rejects_basic_auth(self, client):
        """脚本拿账号密码也不能通过接口取 MCP 密钥"""
        res = client.get("/api/mcp/config", auth=("admin", "admin123"))
        assert res.status_code == 403
        assert "网页" in res.json()["detail"]

        res = client.post("/api/mcp/key/reset", auth=("admin", "admin123"))
        assert res.status_code == 403

    def test_config_rejects_api_key(self, client):
        res = client.get(
            "/api/mcp/config",
            headers={"x-api-key": key_store.get_or_create_key("mcp:admin")},
        )
        assert res.status_code == 401

    def test_config_contains_key_and_url(self, client):
        self._login(client)
        res = client.get("/api/mcp/config")
        assert res.status_code == 200
        data = res.json()["data"]
        assert data["url"].endswith(f"/mcp?key={data['key']}")
        assert data["tools"] == ["parse_share_url", "parse_video_id", "set_cookie"]
        assert "mcpServers" in data["config"]

    @pytest.mark.parametrize("base", ["http://example.com:8080"])
    def test_public_base_env_override(self, client, monkeypatch, base):
        monkeypatch.setenv("PARSE_VIDEO_PUBLIC_BASE_URL", base)
        self._login(client)
        res = client.get("/api/mcp/config")
        assert res.json()["data"]["url"].startswith(base + "/mcp?key=")
