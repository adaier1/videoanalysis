import os
import tempfile
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

from parse_video_py import key_store
from parse_video_py.parser.base import ImgInfo, VideoInfo
from parse_video_py.web import app

AUTH = ("admin", "admin123")
client = TestClient(app)


def test_video_info_headers_field_is_backward_compatible():
    info = VideoInfo("https://example.com/video.mp4", "https://example.com/cover.jpg")
    assert info.headers == {}


def test_get_or_create_key_persists_and_reuses():
    with tempfile.TemporaryDirectory() as d:
        with patch.dict(os.environ, {"PARSE_VIDEO_DATA_DIR": d}):
            key = key_store.get_or_create_key("alice")
            assert key_store.find_owner(key) == "alice"
            assert key_store.get_or_create_key("alice") == key
            assert key_store.get_or_create_key("bob") != key


def test_reset_key_invalidates_old_key():
    with tempfile.TemporaryDirectory() as d:
        with patch.dict(os.environ, {"PARSE_VIDEO_DATA_DIR": d}):
            old = key_store.get_or_create_key("bob")
            new = key_store.reset_key("bob")
            assert new != old
            assert key_store.find_owner(old) is None
            assert key_store.find_owner(new) == "bob"


def test_shortcut_parse_rejects_invalid_key():
    response = client.post(
        "/api/shortcut/parse",
        json={"key": "not-a-real-key", "url": "https://v.douyin.com/abc"},
    )
    body = response.json()
    assert response.status_code == 200
    assert body["code"] == 401
    assert body["success"] is False
    assert body["error_type"] == "invalid_key"
    assert body["message"] == "API Key 无效，请重新配置"


def test_shortcut_parse_get_rejects_invalid_key():
    response = client.get(
        "/api/shortcut/parse", params={"key": "nope", "url": "https://v.douyin.com/abc"}
    )
    body = response.json()
    assert body["code"] == 401
    assert body["success"] is False
    assert body["error_type"] == "invalid_key"
    assert body["message"] == "API Key 无效，请重新配置"


def test_shortcut_parse_get_with_valid_key_and_invalid_url():
    with tempfile.TemporaryDirectory() as d:
        with patch.dict(os.environ, {"PARSE_VIDEO_DATA_DIR": d}):
            key = key_store.get_or_create_key("erin")
            response = client.get(
                "/api/shortcut/parse", params={"key": key, "url": "这不是链接"}
            )
            body = response.json()
            assert body["code"] == 400
            assert body["error_type"] == "invalid_url"
            assert body["message"] == "链接无效，请检查分享内容"


def test_shortcut_parse_rejects_invalid_url():
    with tempfile.TemporaryDirectory() as d:
        with patch.dict(os.environ, {"PARSE_VIDEO_DATA_DIR": d}):
            key = key_store.get_or_create_key("default")
            response = client.post(
                "/api/shortcut/parse", json={"key": key, "url": "这不是链接"}
            )
            body = response.json()
            assert response.status_code == 200
            assert body["code"] == 400
            assert body["success"] is False
            assert body["error_type"] == "invalid_url"
            assert body["message"] == "链接无效，请检查分享内容"


def test_shortcut_parse_failure_returns_standard_alert_message():
    with tempfile.TemporaryDirectory() as d:
        with patch.dict(os.environ, {"PARSE_VIDEO_DATA_DIR": d}):
            key = key_store.get_or_create_key("frank")
            with patch(
                "parse_video_py.web.parse_video_share_url",
                AsyncMock(side_effect=RuntimeError("平台反爬拦截")),
            ):
                response = client.post(
                    "/api/shortcut/parse",
                    json={"key": key, "url": "https://v.douyin.com/abc"},
                )
            body = response.json()
            assert body["code"] == 400
            assert body["success"] is False
            assert body["error_type"] == "parse_failed"
            assert body["message"] == "解析失败，可能暂不支持该平台"
            assert body["detail"] == "平台反爬拦截"


def test_shortcut_parse_success_without_video_url_returns_parse_failed():
    with tempfile.TemporaryDirectory() as d:
        with patch.dict(os.environ, {"PARSE_VIDEO_DATA_DIR": d}):
            key = key_store.get_or_create_key("grace")
            info = VideoInfo("", "https://example.com/cover.jpg")
            with patch(
                "parse_video_py.web.parse_video_share_url",
                AsyncMock(return_value=info),
            ):
                response = client.post(
                    "/api/shortcut/parse",
                    json={"key": key, "url": "https://v.douyin.com/abc"},
                )
            body = response.json()
            assert body["code"] == 400
            assert body["error_type"] == "parse_failed"
            assert body["message"] == "解析失败，可能暂不支持该平台"


def test_shortcut_parse_falls_back_to_first_image_when_no_video():
    with tempfile.TemporaryDirectory() as d:
        with patch.dict(os.environ, {"PARSE_VIDEO_DATA_DIR": d}):
            key = key_store.get_or_create_key("heidi")
            info = VideoInfo(
                video_url="",
                cover_url="https://example.com/cover.jpg",
                title="图集",
                images=[
                    ImgInfo("https://example.com/1.jpg", ""),
                    ImgInfo("https://example.com/2.jpg", "https://example.com/2.mov"),
                ],
            )
            with patch(
                "parse_video_py.web.parse_video_share_url",
                AsyncMock(return_value=info),
            ):
                response = client.post(
                    "/api/shortcut/parse",
                    json={"key": key, "url": "https://www.xiaohongshu.com/explore/abc"},
                )
            body = response.json()
            assert body["code"] == 200
            assert body["success"] is True
            assert body["media_type"] == "image"
            assert body["download_url"] == "https://example.com/1.jpg"
            assert body["message"] == "已获取下载地址"
            assert body["images"] == [
                {"url": "https://example.com/1.jpg", "live_photo_url": ""},
                {
                    "url": "https://example.com/2.jpg",
                    "live_photo_url": "https://example.com/2.mov",
                },
            ]


def test_shortcut_parse_returns_video_media_type():
    with tempfile.TemporaryDirectory() as d:
        with patch.dict(os.environ, {"PARSE_VIDEO_DATA_DIR": d}):
            key = key_store.get_or_create_key("ivan")
            info = VideoInfo("https://example.com/video.mp4", "")
            with patch(
                "parse_video_py.web.parse_video_share_url",
                AsyncMock(return_value=info),
            ):
                response = client.post(
                    "/api/shortcut/parse",
                    json={"key": key, "url": "https://v.douyin.com/abc"},
                )
            body = response.json()
            assert body["media_type"] == "video"
            assert "images" not in body


def test_shortcut_parse_success_returns_download_url_and_headers():
    with tempfile.TemporaryDirectory() as d:
        with patch.dict(os.environ, {"PARSE_VIDEO_DATA_DIR": d}):
            key = key_store.get_or_create_key("carol")
            info = VideoInfo(
                video_url="https://example.com/video.mp4",
                cover_url="https://example.com/cover.jpg",
                title="测试视频",
                headers={"Referer": "https://v.douyin.com/"},
            )
            with patch(
                "parse_video_py.web.parse_video_share_url",
                AsyncMock(return_value=info),
            ):
                response = client.post(
                    "/api/shortcut/parse",
                    json={"key": key, "url": "https://v.douyin.com/abc"},
                )
            body = response.json()
            assert response.status_code == 200
            assert body["code"] == 200
            assert body["success"] is True
            assert body["error_type"] == "success"
            assert body["title"] == "测试视频"
            assert body["media_type"] == "video"
            assert body["download_url"] == "https://example.com/video.mp4"
            assert body["message"] == "已获取下载地址"
            assert body["headers"]["Referer"] == "https://v.douyin.com/"
            assert body["headers"]["User-Agent"]
            assert body.get("cover_url") == "https://example.com/cover.jpg"


def test_shortcut_parse_success_without_parser_headers_falls_back_to_ua():
    with tempfile.TemporaryDirectory() as d:
        with patch.dict(os.environ, {"PARSE_VIDEO_DATA_DIR": d}):
            key = key_store.get_or_create_key("dave")
            info = VideoInfo("https://example.com/video.mp4", "")
            with patch(
                "parse_video_py.web.parse_video_share_url",
                AsyncMock(return_value=info),
            ):
                response = client.post(
                    "/api/shortcut/parse",
                    json={"key": key, "url": "https://v.douyin.com/abc"},
                )
            body = response.json()
            assert body["code"] == 200
            assert body["headers"] == {"User-Agent": body["headers"]["User-Agent"]}
            assert "cover_url" not in body


def test_shortcut_key_get_creates_and_reset_rotates():
    c = TestClient(app)
    with tempfile.TemporaryDirectory() as d:
        with patch.dict(os.environ, {"PARSE_VIDEO_DATA_DIR": d}):
            # 密钥接口只认网页会话，Basic Auth 一律 403
            login = c.post(
                "/login",
                data={"username": "admin", "password": "admin123"},
                follow_redirects=False,
            )
            assert login.status_code == 303
            data = c.get("/api/shortcut/key").json()["data"]
            assert data["owner"] == "admin"
            key1 = data["key"]
            key2 = c.post("/api/shortcut/key/reset").json()["data"]["key"]
            assert key1 != key2
            assert key_store.find_owner(key1) is None
            assert key_store.find_owner(key2) == "admin"


def test_shortcut_key_rejects_basic_auth():
    """密钥只能在网页控制端获取：Basic Auth / API Key 都不能读或重置"""
    c = TestClient(app)
    key = key_store.get_or_create_key("admin")

    for method, path in (
        ("get", "/api/shortcut/key"),
        ("post", "/api/shortcut/key/reset"),
    ):
        res = getattr(c, method)(path, auth=AUTH)
        assert res.status_code == 403
        assert "网页" in res.json()["detail"]

        res = getattr(c, method)(path, headers={"x-api-key": key})
        assert res.status_code == 401

    # 被拒绝的调用不能把 Key 换掉
    assert key_store.find_owner(key) == "admin"
