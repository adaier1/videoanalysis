"""解析历史存储：服务端持久化，网页 / MCP / API / 快捷指令共用一份

设计要点：
- 与 event_log 分开：日志是"发生了什么"的审计流水，历史是"解析过什么"的可复用条目
- 只存成功解析的精简结果（标题、直链、图集地址），不存完整 headers，避免文件膨胀
- 每次写入整文件重写 + 原子替换：条目上限 200，文件最大约几百 KB，换来文件不会无限增长
"""

import json
import os
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

MAX_ENTRIES = 200
MAX_LABEL_LEN = 500
MAX_IMAGES = 30
MAX_URL_LEN = 2000
MAX_TITLE_LEN = 500

CHANNELS = ("web", "mcp", "api", "shortcut")

_entries: List[Dict[str, Any]] = []
_lock = threading.Lock()


def _data_dir() -> Path:
    return Path(os.getenv("PARSE_VIDEO_DATA_DIR", "data"))


def _history_path() -> Path:
    return _data_dir() / "history.jsonl"


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _iso_from_ms(value: Any) -> str:
    """前端历史的时间戳是毫秒，导入时转换成与 event_log 一致的 ISO 字符串"""
    try:
        return datetime.fromtimestamp(float(value) / 1000, tz=timezone.utc).isoformat()
    except (TypeError, ValueError, OSError):
        return _now_iso()


def _text(value: Any, limit: int) -> str:
    if value is None:
        return ""
    return str(value)[:limit]


def _slim_data(data: Any) -> Dict[str, Any]:
    """只保留历史卡片与「复制链接」用得到的字段"""
    if not isinstance(data, dict):
        data = {}
    images: List[Dict[str, str]] = []
    raw_images = data.get("images")
    if isinstance(raw_images, list):
        for img in raw_images[:MAX_IMAGES]:
            if not isinstance(img, dict):
                continue
            url = _text(img.get("url"), MAX_URL_LEN)
            if not url:
                continue
            images.append(
                {
                    "url": url,
                    "live_photo_url": _text(img.get("live_photo_url"), MAX_URL_LEN),
                }
            )
    author = data.get("author") if isinstance(data.get("author"), dict) else {}
    return {
        "title": _text(data.get("title"), MAX_TITLE_LEN),
        "video_url": _text(data.get("video_url"), MAX_URL_LEN),
        "music_url": _text(data.get("music_url"), MAX_URL_LEN),
        "cover_url": _text(data.get("cover_url"), MAX_URL_LEN),
        "images": images,
        "author": {
            "name": _text(author.get("name"), 200),
            "uid": _text(author.get("uid"), 100),
        },
    }


def _normalize(payload: Any) -> Optional[Dict[str, Any]]:
    """把外部输入（本模块 add / 前端导入）收敛成统一条目，非法条目返回 None"""
    if not isinstance(payload, dict):
        return None
    mode = "id" if payload.get("mode") == "id" else "share"
    label = _text(payload.get("label"), MAX_LABEL_LEN).strip()
    if not label:
        return None
    source = _text(payload.get("source"), 40).strip().lower()
    # 旧版前端把 ID 解析记成 "DouYin / 7300000..."，迁移时拆回 source + video_id
    if mode == "id" and " / " in label:
        head, _, tail = label.partition(" / ")
        if head.isalpha() and tail:
            source = source or head.lower()
            label = tail.strip()
    channel = payload.get("channel")
    if channel not in CHANNELS:
        channel = "web"
    raw_t = payload.get("t")
    t = _text(raw_t, 64) if isinstance(raw_t, str) and raw_t else _iso_from_ms(raw_t)
    return {
        "id": _text(payload.get("id"), 32) or uuid.uuid4().hex[:12],
        "t": t,
        "channel": channel,
        "mode": mode,
        "label": label,
        "user": _text(payload.get("user"), 100),
        "source": source,
        "data": _slim_data(payload.get("data")),
    }


def _write_locked() -> None:
    """整文件原子重写（条目有上限，避免 append 模式下文件无限增长）"""
    path = _history_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        with tmp.open("w", encoding="utf-8") as f:
            for entry in _entries:
                f.write(json.dumps(entry, ensure_ascii=False) + "\n")
        os.replace(tmp, path)
    except OSError:
        # 写盘失败不影响解析主流程，内存里仍然有记录
        pass


def load() -> None:
    """重置内存列表并载入已持久化的历史，损坏行跳过"""
    path = _history_path()
    with _lock:
        _entries.clear()
        if not path.is_file():
            return
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except OSError:
            return
        loaded: List[Dict[str, Any]] = []
        for line in lines:
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                continue
            normalized = _normalize(entry)
            if normalized is not None:
                loaded.append(normalized)
        _entries.extend(loaded[-MAX_ENTRIES:])


def add(
    *,
    channel: str,
    mode: str,
    label: str,
    user: str = "",
    source: str = "",
    data: Any = None,
    t: Optional[str] = None,
) -> Dict[str, Any]:
    """追加一条解析历史（最新的在列表末尾，list_entries 时倒序返回）"""
    entry = _normalize(
        {
            "channel": channel,
            "mode": mode,
            "label": label,
            "user": user,
            "source": source,
            "data": data,
            "t": t,
        }
    )
    if entry is None:
        return {}
    with _lock:
        _entries.append(entry)
        if len(_entries) > MAX_ENTRIES:
            del _entries[: len(_entries) - MAX_ENTRIES]
        _write_locked()
    return entry


def list_entries(limit: int = MAX_ENTRIES) -> List[Dict[str, Any]]:
    """按时间倒序返回最近的历史条目"""
    limit = max(1, limit)
    with _lock:
        return list(reversed(_entries[-limit:]))


def clear() -> int:
    """清空历史，返回被清除的条数"""
    with _lock:
        removed = len(_entries)
        _entries.clear()
        _write_locked()
    return removed


def import_entries(raw_entries: Any) -> int:
    """导入前端 localStorage 里的旧历史（一次性迁移），按 label/mode/t 去重"""
    if not isinstance(raw_entries, list):
        return 0
    with _lock:
        existing = {(e["label"], e["mode"], e["t"]) for e in _entries}
        added = 0
        for raw in raw_entries[:MAX_ENTRIES]:
            entry = _normalize(raw)
            if entry is None:
                continue
            key = (entry["label"], entry["mode"], entry["t"])
            if key in existing:
                continue
            existing.add(key)
            _entries.append(entry)
            added += 1
        if added:
            _entries.sort(key=lambda e: e["t"])
            if len(_entries) > MAX_ENTRIES:
                del _entries[: len(_entries) - MAX_ENTRIES]
            _write_locked()
    return added
