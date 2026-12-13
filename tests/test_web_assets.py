"""平台图标静态资源（/assets/icons）的可用性校验。"""

from fastapi.testclient import TestClient

from parse_video_py import VideoSource
from parse_video_py.web import _get_icons_dir, app

# 绿洲（weibo.cn）抓不到稳定的官方图标，前端回退品牌色单字，故允许缺失
KNOWN_MISSING = {"lvzhou"}


def test_icon_route_serves_png():
    client = TestClient(app)
    response = client.get("/assets/icons/bilibili.png")
    assert response.status_code == 200
    assert response.headers["content-type"] == "image/png"
    assert response.content[:8] == b"\x89PNG\r\n\x1a\n"


def test_unknown_icon_returns_404():
    client = TestClient(app)
    assert client.get("/assets/icons/not-a-platform.png").status_code == 404


def test_every_platform_has_icon_asset():
    icons = _get_icons_dir()
    assert icons.is_dir()
    missing = {
        source.value
        for source in VideoSource
        if not (icons / f"{source.value}.png").is_file()
    }
    assert missing <= KNOWN_MISSING


def test_icon_assets_stay_small():
    """图标是 64px PNG，单个文件过大会拖慢首屏。"""
    oversized = [
        p.name for p in _get_icons_dir().glob("*.png") if p.stat().st_size > 40_000
    ]
    assert oversized == []
