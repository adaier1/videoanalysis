"""抓取各平台站点图标，归一化成 64px PNG 落到 templates/icons/。

图标随包分发（`/assets/icons/<平台>.png`），WebUI 的 Cookie 卡片直接用本地文件，
不依赖外网图标服务。平台集合以 `VideoSource` 为准，文件名 = 枚举值。

用法（开发期一次性维护，运行时不调用）：

    pip install pillow httpx
    python scripts/fetch_platform_icons.py            # 真正写入
    python scripts/fetch_platform_icons.py --dry-run  # 只报告，不改文件

图标来源按优先级尝试：站点 apple-touch-icon → 站点 favicon → 公共图标代理，
取其中可用分辨率最高的一张。个别平台有手工指定的源（见 OVERRIDES）。
图标是各平台的品牌标识，仅用于识别对应平台，版权归各平台所有。
"""

import hashlib
import io
import os
import sys

import httpx
from PIL import Image

ICON_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "src",
    "parse_video_py",
    "templates",
    "icons",
)

# 平台枚举值 -> 候选域名（第一个为主域，后面是备用域）
DOMAINS = {
    "douyin": ["www.douyin.com"],
    "kuaishou": ["www.kuaishou.com"],
    "redbook": ["www.xiaohongshu.com"],
    "bilibili": ["www.bilibili.com"],
    "weibo": ["weibo.com"],
    "weishi": ["isee.weishi.qq.com", "weishi.qq.com"],
    "xigua": ["www.ixigua.com"],
    "zuiyou": ["www.xiaochuankeji.cn"],
    "lishipin": ["www.pearvideo.com"],
    "haokan": ["haokan.baidu.com"],
    "huya": ["www.huya.com"],
    "acfun": ["www.acfun.cn"],
    "qqvideo": ["v.qq.com"],
    "sohu": ["tv.sohu.com"],
    "cctv": ["tv.cctv.com"],
    "pipixia": ["h5.pipix.com", "www.pipix.com"],
    "pipigaoxiao": ["h5.pipigx.com", "www.pipigx.com"],
    "quanmin": ["quanmin.baidu.com"],
    "quanminkge": ["kg.qq.com"],
    "sixroom": ["6.cn"],
    "meipai": ["meipai.com", "www.meipai.com"],
    "doupai": ["doupai.cc"],
    "xinpianchang": ["xinpianchang.com"],
    "twitter": ["x.com"],
}

# 手工指定：站点根域图标带活动角标 / 公共代理给的是字母占位图时，改用这些源
OVERRIDES = {
    "bilibili": [
        "https://s1.hdslb.com/bfs/static/jinkela/long/images/favicon.ico",
    ],
    "pipixia": ["https://www.google.com/s2/favicons?domain=pipix.com&sz=128"],
    "weishi": ["https://icon.horse/icon/weishi.qq.com"],
}

# 抓不到稳定官方图标的平台：保留前端品牌色单字回退（tests/test_web_assets.py 同步放行）
KNOWN_MISSING = {"lvzhou"}

UA = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/126.0 Safari/537.36"
    ),
}


def candidates(domain):
    return [
        "https://%s/apple-touch-icon.png" % domain,
        "https://%s/apple-touch-icon-precomposed.png" % domain,
        "https://%s/favicon.png" % domain,
        "https://www.google.com/s2/favicons?domain=%s&sz=128" % domain,
        "https://icon.horse/icon/%s" % domain,
        "https://icons.duckduckgo.com/ip3/%s.ico" % domain,
        "https://%s/favicon.ico" % domain,
    ]


def fetch(url):
    """下载并校验，返回 (像素边长, PNG 字节)；非图片、空白图或失败返回 None。"""
    try:
        resp = httpx.get(url, headers=UA, timeout=12, follow_redirects=True)
    except Exception:  # noqa: BLE001 —— 网络问题直接跳过该候选
        return None
    if resp.status_code != 200 or len(resp.content) < 200:
        return None
    if "html" in (resp.headers.get("content-type") or ""):
        return None
    try:
        image = Image.open(io.BytesIO(resp.content))
        image.load()
    except Exception:  # noqa: BLE001 —— 非栅格图（如返回 HTML/SVG）
        return None
    if is_blank(image):
        return None
    return int(max(image.size)), to_png(image)


def is_blank(image):
    """拦掉代理返回的全透明 / 纯色占位图（256px 却只有几百字节的那种）。

    注意不能按「颜色数少」判空白：B 站、X 这类单色图形标只有一两种颜色，是正常图标。
    """
    flat = image.convert("RGBA")
    if flat.getextrema()[3][1] == 0:  # 完全透明
        return True
    colors = flat.convert("RGB").getcolors(maxcolors=256)
    return colors is not None and len(colors) == 1  # 纯色块


def to_png(image):
    """居中补成正方形后缩到 64px，保留透明通道。"""
    image = image.convert("RGBA")
    width, height = image.size
    side = max(width, height)
    canvas = Image.new("RGBA", (side, side), (0, 0, 0, 0))
    canvas.paste(image, ((side - width) // 2, (side - height) // 2), image)
    if side != 64:
        canvas = canvas.resize((64, 64), Image.LANCZOS)
    buf = io.BytesIO()
    canvas.save(buf, "PNG", optimize=True)
    return buf.getvalue()


def best_icon(platform):
    # 手工指定过来源的平台只认指定源：公共代理常给出「字母占位图」或活动角标版
    if platform in OVERRIDES:
        urls = OVERRIDES[platform]
    else:
        urls = []
        for domain in DOMAINS.get(platform, []):
            urls.extend(candidates(domain))
    best = None
    for url in urls:
        got = fetch(url)
        if not got:
            continue
        if best is None or got[0] > best[0]:
            best = (got[0], got[1], url)
        if best[0] >= 120:  # 已有高清图，不再试后面的源
            break
    return best


def main(argv):
    dry_run = "--dry-run" in argv
    only = [arg for arg in argv if not arg.startswith("-")]
    platforms = sorted(DOMAINS)
    if only:
        platforms = [p for p in platforms if p in only]
    os.makedirs(ICON_DIR, exist_ok=True)
    seen = {}
    for platform in platforms:
        got = best_icon(platform)
        if not got:
            # 之前能抓到、现在抓不到的平台不要覆盖已有文件
            existing = os.path.join(ICON_DIR, platform + ".png")
            state = "已存在则保留" if os.path.exists(existing) else "缺失"
            print("%-13s MISS (%s)" % (platform, state))
            continue
        side, payload, url = got
        digest = hashlib.sha1(payload).hexdigest()[:10]
        if digest in seen:
            # 拿到的其实是别家图标（代理占位图），宁可回退单字也不用错图
            print("%-13s SKIP 与 %s 相同 %s" % (platform, seen[digest], url))
            continue
        seen[digest] = platform
        path = os.path.join(ICON_DIR, platform + ".png")
        if not dry_run:
            with open(path, "wb") as fh:
                fh.write(payload)
        print("%-13s OK   %3dpx %5dB %s" % (platform, side, len(payload), url))
    print("\n未收录（前端回退单字）：%s" % ", ".join(sorted(KNOWN_MISSING)))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
