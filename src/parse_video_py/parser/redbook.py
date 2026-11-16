import re
from typing import Any, Dict

import yaml

from ..utils import create_async_client
from .base import BaseParser, ImgInfo, VideoAuthor, VideoInfo

# 小红书对无 Cookie / 非桌面 UA 的请求会跳转到登录页或 /404 风控页，
# 这两类页面的 window.__INITIAL_STATE__ 里根本没有 note 节点，
# 直接下标访问会抛 KeyError('note')，对外表现为「分享链接解析失败：'note'」。
LOGIN_URL_HINTS = ("/login", "/website-login")
BLOCKED_URL_HINTS = ("/404", "error_code=300031")


class RedBook(BaseParser):
    """
    小红书
    """

    # 固定桌面端 UA：fake_useragent 在部分环境取不到 Windows UA 会回退，
    # 移动端 UA 更容易被小红书判定为需要登录，导致拿不到笔记数据
    DESKTOP_USER_AGENT = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
    )

    def _headers(self) -> Dict[str, str]:
        headers = {
            "User-Agent": self.DESKTOP_USER_AGENT,
            "Accept": (
                "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"
            ),
            "Accept-Language": "zh-CN,zh;q=0.9",
            "Referer": "https://www.xiaohongshu.com/",
        }
        # 已在「Cookie 管理」保存的小红书 Cookie 会自动带上，用于绕过登录墙
        cookie = self.get_cookie_header()
        if cookie:
            headers["Cookie"] = cookie
        return headers

    async def parse_share_url(self, share_url: str) -> VideoInfo:
        async with create_async_client(follow_redirects=True) as client:
            response = await client.get(share_url, headers=self._headers())
            response.raise_for_status()

        self._ensure_not_blocked(str(response.url))

        json_data = self._load_initial_state(response.text)
        note = self._extract_note(json_data)

        image_list = note.get("imageList") or []

        # 视频地址
        video_url = ""
        h264_data = (
            note.get("video", {}).get("media", {}).get("stream", {}).get("h264", [])
            or []
        )
        if len(h264_data) > 0:
            video_url = h264_data[0].get("masterUrl", "")

        # 获取图集图片地址
        images = []
        if len(video_url) <= 0:
            for img_item in image_list:
                url_default = img_item.get("urlDefault", "")
                if not url_default:
                    continue
                # 个别图片有水印, 替换图片域名
                image_id = url_default.split("/")[-1].split("!")[0]
                # 如果链接中带有 spectrum/ , 替换域名时需要带上
                spectrum_str = "spectrum/" if "spectrum" in url_default else ""
                new_url = (
                    "https://ci.xiaohongshu.com/notes_pre_post/"
                    + f"{spectrum_str}{image_id}"
                    + "?imageView2/format/jpg"
                )
                img_info = ImgInfo(url=new_url)
                # 如果原图片网址中没有 notes_pre_post 关键字，不支持替换域名，使用原域名
                if "notes_pre_post" not in url_default:
                    new_url = url_default
                    img_info.url = url_default
                # 是否有 livephoto 视频地址
                if img_item.get("livePhoto", False) and (
                    h264_data := img_item.get("stream", {}).get("h264", [])
                ):
                    img_info.live_photo_url = h264_data[0]["masterUrl"]
                images.append(img_info)

        user_info = note.get("user") or {}
        video_info = VideoInfo(
            video_url=video_url,
            cover_url=image_list[0].get("urlDefault", "") if image_list else "",
            title=note.get("title", ""),
            images=images,
            author=VideoAuthor(
                uid=user_info.get("userId", ""),
                name=user_info.get("nickname", ""),
                avatar=user_info.get("avatar", ""),
            ),
            # 小红书图集有防盗链，下载时需要带 Referer
            headers={
                "User-Agent": self.DESKTOP_USER_AGENT,
                "Referer": "https://www.xiaohongshu.com/",
            },
        )
        return video_info

    @staticmethod
    def _ensure_not_blocked(final_url: str) -> None:
        """根据重定向后的落地页判断是否被登录墙 / 风控页拦截"""
        if any(hint in final_url for hint in LOGIN_URL_HINTS):
            raise RuntimeError(
                "小红书要求登录后才能查看该笔记（请求被跳转到登录页）："
                "请在「Cookie 管理」中保存小红书 Cookie 后重试"
            )
        if any(hint in final_url for hint in BLOCKED_URL_HINTS):
            raise RuntimeError(
                "小红书提示当前笔记暂时无法浏览："
                "笔记可能已删除、设为仅自己可见，或分享链接已过期，请在 App 中重新复制分享链接"
            )

    @staticmethod
    def _load_initial_state(html: str) -> Dict[str, Any]:
        pattern = re.compile(
            pattern=r"window\.__INITIAL_STATE__\s*=\s*(.*?)</script>",
            flags=re.DOTALL,
        )
        find_res = pattern.search(html)

        if not find_res or not find_res.group(1):
            raise RuntimeError(
                "小红书页面解析失败：未找到 __INITIAL_STATE__ 数据，"
                "页面可能被风控拦截，请稍后重试或配置小红书 Cookie"
            )

        try:
            json_data = yaml.safe_load(find_res.group(1))
        except yaml.YAMLError as err:
            raise RuntimeError(f"小红书页面数据解析失败：{err}") from err

        if not isinstance(json_data, dict):
            raise RuntimeError("小红书页面数据格式异常：__INITIAL_STATE__ 不是对象")

        return json_data

    @staticmethod
    def _extract_note(json_data: Dict[str, Any]) -> Dict[str, Any]:
        """从页面状态里取出笔记详情，缺数据时给出可读的错误原因"""
        note_state = json_data.get("note")
        if not isinstance(note_state, dict):
            raise RuntimeError(
                "小红书未返回笔记数据（页面中没有 note 节点）："
                "通常是触发了登录墙或风控，请在「Cookie 管理」中保存小红书 Cookie 后重试"
            )

        note_id = note_state.get("currentNoteId")
        # 验证返回：小红书的分享链接有有效期，过期后会返回 undefined
        if not note_id or note_id == "undefined":
            raise RuntimeError(
                "小红书未返回有效的笔记 ID：分享链接可能已过期，"
                "请在 App 中重新复制分享链接后再试"
            )

        detail_map = note_state.get("noteDetailMap") or {}
        note = (detail_map.get(note_id) or {}).get("note")
        if not isinstance(note, dict) or not note:
            raise RuntimeError(
                "小红书未返回笔记详情：笔记可能已删除、被限流或需要登录，"
                "请确认链接可正常打开，或配置小红书 Cookie 后重试"
            )

        return note

    async def parse_video_id(self, video_id: str) -> VideoInfo:
        raise NotImplementedError("小红书暂不支持直接解析视频ID")
