"""解析历史（服务端存储）的接口与来源判定测试"""

import json

from fastapi.testclient import TestClient

from parse_video_py import history_store, key_store
from parse_video_py.parser.base import VideoInfo
from parse_video_py.web import app

AUTH = ("admin", "admin123")


def _info() -> VideoInfo:
    return VideoInfo(
        video_url="https://cdn.example.com/v.mp4",
        cover_url="https://cdn.example.com/c.jpg",
        title="测试视频标题",
    )


async def _fake_share(_url: str) -> VideoInfo:
    return _info()


async def _fake_id(_source, _video_id: str) -> VideoInfo:
    return _info()


def _client() -> TestClient:
    history_store.load()
    return TestClient(app)


def test_add_and_list_newest_first(tmp_path):
    history_store.load()
    history_store.add(channel="web", mode="share", label="https://a.com/1", data={})
    history_store.add(channel="mcp", mode="share", label="https://a.com/2", data={})

    entries = history_store.list_entries()
    assert [e["label"] for e in entries] == ["https://a.com/2", "https://a.com/1"]
    assert entries[0]["channel"] == "mcp"
    assert (
        len((tmp_path / "history.jsonl").read_text(encoding="utf-8").splitlines()) == 2
    )


def test_entries_are_slim_and_capped(tmp_path):
    history_store.load()
    history_store.add(
        channel="web",
        mode="share",
        label="https://a.com/1",
        data={
            "title": "标题",
            "video_url": "https://cdn/v.mp4",
            "headers": {"Referer": "secret"},
            "images": [{"url": f"https://cdn/{i}.jpg"} for i in range(40)],
        },
    )
    entry = history_store.list_entries()[0]
    assert entry["data"]["title"] == "标题"
    assert "headers" not in entry["data"]
    assert len(entry["data"]["images"]) == history_store.MAX_IMAGES


def test_entries_capped_at_max():
    history_store.load()
    for i in range(history_store.MAX_ENTRIES + 5):
        history_store.add(channel="web", mode="share", label=f"https://a.com/{i}")
    entries = history_store.list_entries()
    assert len(entries) == history_store.MAX_ENTRIES
    assert entries[0]["label"] == f"https://a.com/{history_store.MAX_ENTRIES + 4}"


def test_history_api_requires_login():
    client = _client()
    assert client.get("/api/history").status_code == 401
    assert client.post("/api/history/clear").status_code == 401
    assert client.post("/api/history/import", json={"entries": []}).status_code == 401


def test_web_parse_records_history_with_web_channel(monkeypatch):
    client = _client()
    monkeypatch.setattr("parse_video_py.web.parse_video_share_url", _fake_share)
    client.post(
        "/login",
        data={"username": "admin", "password": "admin123"},
        follow_redirects=False,
    )
    response = client.get(
        "/video/share/url/parse", params={"url": "https://v.douyin.com/abc/"}
    )
    assert response.json()["code"] == 200

    data = client.get("/api/history").json()["data"]["entries"]
    assert len(data) == 1
    assert data[0]["channel"] == "web"
    assert data[0]["user"] == "admin"
    assert data[0]["mode"] == "share"
    assert data[0]["label"] == "https://v.douyin.com/abc/"
    assert data[0]["data"]["title"] == "测试视频标题"


def test_api_parse_with_key_records_api_channel(monkeypatch):
    client = _client()
    monkeypatch.setattr("parse_video_py.web.parse_video_share_url", _fake_share)
    key = key_store.get_or_create_key("admin")

    response = client.get(
        "/video/share/url/parse",
        params={"url": "https://v.douyin.com/key/", "key": key},
    )
    assert response.json()["code"] == 200

    entries = history_store.list_entries()
    assert entries[0]["channel"] == "api"
    assert entries[0]["user"] == "admin"


def test_mcp_key_records_mcp_channel(monkeypatch):
    client = _client()
    monkeypatch.setattr("parse_video_py.web.parse_video_share_url", _fake_share)
    key = key_store.get_or_create_key("mcp:admin")

    client.get(
        "/video/share/url/parse",
        params={"url": "https://v.douyin.com/mcp/", "key": key},
    )

    entries = history_store.list_entries()
    assert entries[0]["channel"] == "mcp"
    # 展示层去掉 mcp: 前缀
    assert entries[0]["user"] == "admin"


def test_shortcut_parse_records_shortcut_channel(monkeypatch):
    client = _client()
    monkeypatch.setattr("parse_video_py.web.parse_video_share_url", _fake_share)
    key = key_store.get_or_create_key("admin")

    response = client.post(
        "/api/shortcut/parse",
        json={"key": key, "url": "https://v.kuaishou.com/short/"},
    )
    assert response.json()["success"] is True

    entries = history_store.list_entries()
    assert entries[0]["channel"] == "shortcut"


def test_id_parse_records_source(monkeypatch):
    client = _client()
    monkeypatch.setattr("parse_video_py.web.parse_video_id", _fake_id)
    client.get(
        "/video/id/parse",
        params={"source": "douyin", "video_id": "7300000000000000000"},
        auth=AUTH,
    )
    entry = history_store.list_entries()[0]
    assert entry["mode"] == "id"
    assert entry["label"] == "7300000000000000000"
    assert entry["source"] == "douyin"


def test_failed_parse_does_not_record_history(monkeypatch):
    client = _client()

    async def boom(_url):
        raise RuntimeError("解析炸了")

    monkeypatch.setattr("parse_video_py.web.parse_video_share_url", boom)
    client.get(
        "/video/share/url/parse", params={"url": "https://v.douyin.com/bad/"}, auth=AUTH
    )
    assert history_store.list_entries() == []


def test_import_dedupes_and_clear_resets():
    client = _client()
    payload = {
        "entries": [
            {
                "label": "https://a.com/1",
                "mode": "share",
                "t": 1700000000000,
                "data": {},
            },
            {
                "label": "https://a.com/2",
                "mode": "share",
                "t": 1700000001000,
                "data": {},
            },
            {"label": "", "mode": "share", "t": 1700000002000, "data": {}},
        ]
    }
    first = client.post("/api/history/import", json=payload, auth=AUTH).json()
    assert first["data"]["imported"] == 2
    second = client.post("/api/history/import", json=payload, auth=AUTH).json()
    assert second["data"]["imported"] == 0
    assert len(history_store.list_entries()) == 2

    cleared = client.post("/api/history/clear", auth=AUTH).json()
    assert cleared["data"]["removed"] == 2
    assert history_store.list_entries() == []


def test_import_splits_legacy_id_label():
    client = _client()
    payload = {
        "entries": [
            {
                "label": "DouYin / 7300000000000000000",
                "mode": "id",
                "t": 1700000000000,
                "data": {},
            }
        ]
    }
    client.post("/api/history/import", json=payload, auth=AUTH)
    entry = history_store.list_entries()[0]
    assert entry["label"] == "7300000000000000000"
    assert entry["source"] == "douyin"


def test_history_persists_across_reload(tmp_path):
    history_store.load()
    history_store.add(
        channel="web", mode="share", label="https://a.com/1", data={"title": "持久化"}
    )
    history_store.load()
    entries = history_store.list_entries()
    assert len(entries) == 1
    assert entries[0]["data"]["title"] == "持久化"
    raw = json.loads((tmp_path / "history.jsonl").read_text(encoding="utf-8").strip())
    assert raw["label"] == "https://a.com/1"
