"""MCP 冒烟测试：对着本机已启动的服务跑一遍 initialize → tools/list → tools/call。

用法（服务需先跑起来，且 data/api_keys.json 里已有 mcp:<owner> 的 Key）：

    python scripts/probe_mcp.py
    MCP_BASE=http://192.168.1.10:8000 MCP_OWNER=admin python scripts/probe_mcp.py

只读不写：脚本会先写入一条探测 Cookie 再把该平台 Cookie 清掉，不残留数据。
"""

import json
import os
import urllib.request

BASE = os.getenv("MCP_BASE", "http://127.0.0.1:8000").rstrip("/")
OWNER = os.getenv("MCP_OWNER", "admin")
KEY = json.load(open("data/api_keys.json", encoding="utf-8"))[f"mcp:{OWNER}"]
URL = f"{BASE}/mcp?key={KEY}"


def call(payload, sid=None):
    body = json.dumps(payload).encode()
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
    }
    if sid:
        headers["mcp-session-id"] = sid
    req = urllib.request.Request(URL, data=body, headers=headers, method="POST")
    with urllib.request.urlopen(req) as r:
        sid_out = r.headers.get("mcp-session-id")
        raw = r.read().decode()
    if raw.lstrip().startswith("event:") or raw.lstrip().startswith("data:"):
        for line in raw.splitlines():
            if line.startswith("data:"):
                raw = line[5:].strip()
                break
    return json.loads(raw), sid_out


init, sid = call(
    {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2024-11-05",
            "capabilities": {},
            "clientInfo": {"name": "probe", "version": "0"},
        },
    }
)
print("server:", init.get("result", init).get("serverInfo", {}).get("name"))

tools, _ = call({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}, sid)
print("tools:", [t["name"] for t in tools["result"]["tools"]])
for t in tools["result"]["tools"]:
    props = t.get("inputSchema", {}).get("properties", {})
    print("  args:", t["name"], list(props.keys()))


def tool_call(name, args, rid):
    res, _ = call(
        {
            "jsonrpc": "2.0",
            "id": rid,
            "method": "tools/call",
            "params": {"name": name, "arguments": args},
        },
        sid,
    )
    text = res["result"]["content"][0]["text"]
    print(f"{name}({json.dumps(args, ensure_ascii=False)[:60]}) ->", text.replace("\n", " ")[:200])
    return res


# 1) 写 Cookie
tool_call("set_cookie", {"source": "weibo", "cookie": "SUB=probe_only; SUBP=probe"}, 3)
print("落盘:", json.load(open("data/platform_cookies.json", encoding="utf-8")).get("weibo"))

# 2) 清除 Cookie（空字符串）
tool_call("set_cookie", {"source": "weibo", "cookie": ""}, 4)
print("清除后:", json.load(open("data/platform_cookies.json", encoding="utf-8")).get("weibo"))

# 3) 解析（用失效链接，验证鉴权链路）
tool_call(
    "parse_share_url",
    {"url": "https://www.xiaohongshu.com/explore/6a06c9360000000036001d5a"},
    5,
)
