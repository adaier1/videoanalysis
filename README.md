# Video Analysis · 视频去水印解析服务

多平台视频 / 图集解析服务，支持 **WebUI 控制台**、**HTTP API**、**iOS 快捷指令**、**MCP（AI 客户端）** 四种调用方式。

核心解析能力来自 [wujunwei928/parse-video-py](https://github.com/wujunwei928/parse-video-py)，本项目在其之上补充了：

- Docker Compose 一键部署，镜像发布在 GHCR
- 深色 WebUI：分享链接 / 视频 ID 双标签解析、结果卡片、视频 / 音乐 / 封面 / 图集直链下载
- 登录鉴权（会话 Cookie + Basic Auth）、API Key、解析历史与操作日志
- iOS 快捷指令专用解析接口（直接返回下载直链，不代下载）
- MCP 服务（Streamable HTTP），AI 客户端可直接调用解析能力
- 平台 Cookie 管理，解锁 B 站 1080P / 4K、提升小红书 / 微博成功率

许可证沿用原项目（MIT，见 [LICENSE](LICENSE)）。

---

## 快速部署（Docker Compose）

`docker-compose.yml`

```yaml
services:
  videoanalysis:
    image: ghcr.io/adaier1/videoanalysis:latest
    container_name: videoanalysis
    restart: unless-stopped

    ports:
      - "8000:8000"

    volumes:
      - /volume1/docker/videoanalysis/data:/app/data

    healthcheck:
      test:
        - CMD
        - python
        - -c
        - "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=5)"
      interval: 30s
      timeout: 10s
      retries: 3
      start_period: 15s
```

启动：

```shell
docker compose up -d
```

> 部署前请把数据卷路径改成自己的目录：群晖一般是 `/volume1/docker/videoanalysis/data`，普通 Linux 可用 `/opt/videoanalysis/data`。该目录保存账号、API Key、平台 Cookie、解析历史，**必须挂载**，否则重启后全部丢失。

镜像也可单独拉取：

```shell
docker pull ghcr.io/adaier1/videoanalysis:latest
```

首次访问 http://127.0.0.1:8000/ 会跳转登录页，默认账号 `admin` / `admin123`，**登录后请立刻在「设置」页修改**。公网部署务必修改默认凭据。

### 可选环境变量

需要代理或反向代理时，在 `docker-compose.yml` 的服务下追加：

```yaml
    environment:
      - PARSE_VIDEO_PROXY=http://127.0.0.1:7890
      - PARSE_VIDEO_PUBLIC_BASE_URL=https://video.example.com
```

| 变量 | 作用 |
| --- | --- |
| `PARSE_VIDEO_USERNAME` / `PARSE_VIDEO_PASSWORD` | 首次启动的初始账号，仅在 `data/credentials.json` 不存在时生效；设置页保存过凭据后以文件为准 |
| `PARSE_VIDEO_DATA_DIR` | 数据目录，默认 `data`（容器内 `/app/data`） |
| `PARSE_VIDEO_PROXY` | 解析请求走的 HTTP 代理，格式 `http://[user:pass@]host:port`，留空直连 |
| `PARSE_VIDEO_PUBLIC_BASE_URL` | 对外访问地址，用于生成 MCP 完整链接；不设置时按请求头推断，反向代理场景建议显式指定（快捷指令地址由浏览器按当前域名拼出，不受影响） |

### 从源码构建（本地调试）

```shell
docker compose -f docker-compose.local.yml up -d --build
```

数据目录挂到源码下的 `./data`，容器名 `videoanalysis-local`。

---

## WebUI 使用

- **解析**：粘贴整段分享文案或纯链接即可（服务端会自己提取 URL）；也可切到「视频 ID」标签，选平台 + 填 ID。
- **下载**：结果卡片列出视频 / 音乐 / 封面 / 图集图片直链，可单个复制、下载或一键复制全部链接。部分平台（B 站、微博等）的直链需要 Referer，下载时由浏览器携带。
- **设置**：修改账号密码、管理各平台 Cookie、查看 iOS 快捷指令调用地址、复制 MCP 地址与客户端配置。
- **历史 / 日志**：历史在服务端保存（`data/history.jsonl`，上限 200 条），网页、API、MCP、快捷指令共用同一份，带来源徽章。

---

## API 使用方法

### 鉴权

三种方式任选其一：

| 方式 | 用法 | 适用范围 |
| --- | --- | --- |
| 会话 Cookie | 浏览器登录后自动携带 `pv_session` | 网页 |
| Basic Auth | `-u 'admin:密码'` | 脚本、CI |
| API Key | 请求头 `X-API-Key: <key>` 或查询参数 `?key=<key>` | 脚本、第三方集成 |

API Key **只在网页控制端的「设置」页可见**：快捷指令 Key 在「iOS 快捷指令 API」，MCP 密钥在「MCP 服务」，点「复制」即可。服务端不通过接口下发密钥——读取 / 重置密钥的接口只接受网页登录态（会话 Cookie），用 Basic Auth 调用返回 403，用 API Key 调用返回 401。MCP 密钥同样能调解析接口，两者都按登录账号隔离。**Key 只能用于「解析」和「写入平台 Cookie」，账号修改、日志、Cookie 读取等接口仍然要求登录态**，即 Key 无法提权。

`GET /healthz` 不需要任何鉴权，可直接用于探活。

### 1. 分享链接解析

```shell
curl -G -u 'admin:admin123' 'http://127.0.0.1:8000/video/share/url/parse' \
  --data-urlencode 'url=7.43 复制打开抖音，看看【xxx】的作品 https://v.douyin.com/xxxxx/' | jq
```

参数 `url` 支持纯链接，也支持整段分享文案（服务端用正则提取链接）。含中文和 `&` 的文案**务必用 `--data-urlencode` 编码**，否则会被截断。

用 API Key 调用：

```shell
curl -G -H 'X-API-Key: <你的key>' 'http://127.0.0.1:8000/video/share/url/parse' \
  --data-urlencode 'url=https://v.douyin.com/xxxxx/'
```

响应（HTTP 状态码固定 200，成败看 body 里的 `code`）：

```json
{
  "code": 200,
  "msg": "解析成功",
  "data": {
    "video_url": "https://example.com/video.mp4",
    "cover_url": "https://example.com/cover.jpg",
    "title": "视频标题",
    "music_url": "https://example.com/music.mp3",
    "images": [],
    "author": {
      "uid": "author_uid",
      "name": "作者昵称",
      "avatar": "https://example.com/avatar.jpg"
    },
    "headers": {
      "User-Agent": "Mozilla/5.0 ...",
      "Referer": "https://www.bilibili.com/"
    }
  }
}
```

**返回字段（`data`）**

`data` 是固定结构的 `VideoInfo`，空值字段也会一并输出（如 `images: []`、`headers: {}`）。字段含义：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `video_url` | string | 视频无水印直链，纯图集内容为空 |
| `cover_url` | string | 视频封面 / 首图 |
| `title` | string | 视频标题或笔记文案 |
| `music_url` | string | 背景音乐直链，多数平台为空 |
| `images` | array | 图集图片列表，视频帖为 `[]` |
| `images[].url` | string | 图集图片地址（已替换为高清地址） |
| `images[].live_photo_url` | string | LivePhoto 实况视频，仅小红书 / 抖音部分内容 |
| `author.uid` | string | 作者 ID |
| `author.name` | string | 作者昵称 |
| `author.avatar` | string | 作者头像 |
| `headers` | object | 下载直链建议携带的请求头（Referer / UA / 临时 Token），`{}` 表示不需要 |

以普通视频帖为例，省略空字段后 `data` 内部就是：

```json
{
  "author": {
    "uid": "uid",
    "name": "name",
    "avatar": "https://xxx"
  },
  "title": "记录美好生活#峡谷天花板",
  "video_url": "https://xxx",
  "music_url": "https://yyy",
  "cover_url": "https://zzz"
}
```

失败示例：

```json
{ "code": 400, "msg": "未检测到有效的分享链接" }
{ "code": 500, "msg": "解析失败的具体原因" }
```

> 除 `video_url`（图集为 `images` 首图）外，其余字段都可能为空，调用方务必判空再用。`/video/id/parse` 的 `data` 结构完全相同。

### 2. 按「平台 + 视频 ID」解析

```shell
curl -G -u 'admin:admin123' 'http://127.0.0.1:8000/video/id/parse' \
  --data-urlencode 'source=douyin' \
  --data-urlencode 'video_id=7xxxxxxxxxxxxxxxxxx'
```

`source` 取值（非法值返回 422）：

| 平台 | source | 平台 | source |
| --- | --- | --- | --- |
| 抖音 / 抖音火山版 | `douyin` | 哔哩哔哩 | `bilibili` |
| 快手 | `kuaishou` | 小红书 | `redbook` |
| 皮皮虾 | `pipixia` | 微博 | `weibo` |
| 微视 | `weishi` | 西瓜视频 | `xigua` |
| 绿洲 | `lvzhou` | 最右 | `zuiyou` |
| 度小视 | `quanmin` | 梨视频 | `lishipin` |
| 皮皮搞笑 | `pipigaoxiao` | 虎牙 | `huya` |
| AcFun | `acfun` | 逗拍 | `doupai` |
| 美拍 | `meipai` | 全民K歌 | `quanminkge` |
| 六间房 | `sixroom` | 新片场 | `xinpianchang` |
| 好看视频 | `haokan` | 腾讯视频 | `qqvideo` |
| 搜狐视频 | `sohu` | 央视网 | `cctv` |
| Twitter/X | `twitter` | | |

> 并非所有平台都支持 ID 解析，小红书只支持分享链接；ID 解析失败时优先改用分享链接。

### 3. 其他接口

| 方法 | 路径 | 说明 | 鉴权 |
| --- | --- | --- | --- |
| GET | `/healthz` | 健康检查，返回 `{"status":"ok"}` | 无 |
| GET / POST | `/video/share/url/parse`、`/video/id/parse` | 解析接口，见上文 | 登录、Basic 或 Key |
| POST | `/api/settings/cookies` | 保存 / 清除平台 Cookie（`source` + `cookie`，空串为清除） | 登录或 API Key |
| GET | `/api/settings/cookies` | 列出已保存的平台 Cookie（含明文，仅网页可见） | 仅网页会话 |
| GET / POST | `/api/settings/credentials` | 查看用户名 / 修改账号密码（改后所有会话失效） | 登录 |
| POST | `/api/shortcut/key/reset` | 重置快捷指令 Key，旧 Key 立即失效 | 仅网页会话 |
| POST | `/api/mcp/key/reset` | 重置 MCP 密钥，旧链接立即失效 | 仅网页会话 |
| GET | `/api/history` | 解析历史（`limit` 可选） | 登录 |
| POST | `/api/history/clear` | 清空历史 | 登录 |
| GET | `/api/events` | 操作日志（`limit` 默认 200） | 登录 |

> 会返回密钥或 Cookie 明文的接口（`/api/shortcut/key`、`/api/mcp/config`、两个 `*/key/reset`、`GET /api/settings/cookies`）只服务于网页设置页：只认会话 Cookie，Basic Auth 返回 403、API Key 返回 401。脚本里请用设置页复制的 Key；Cookie 只开放「写入」，不开放读取。

写入平台 Cookie 示例（B 站 Cookie 可解锁 1080P / 4K）：

```shell
curl -u 'admin:admin123' -X POST 'http://127.0.0.1:8000/api/settings/cookies' \
  -H 'Content-Type: application/json' \
  -d '{"source":"bilibili","cookie":"SESSDATA=xxx; bili_jct=yyy"}'
```

Cookie 长度上限 8000 字符；保存后仅回执平台与长度，不回显 Cookie 内容。读取接口只允许网页会话，脚本无法拉取已保存的 Cookie。

---

## 快捷解析（iOS 快捷指令）

服务端只返回下载直链，**不代下载、不落盘**，由 iPhone 本机下载后存入相册或「文件」。视频和图集共用同一接口。

### 1. 获取调用地址

Key 只在网页控制端可见：登录后进入「设置」→「iOS 快捷指令 API」，输入框里就是带 Key 的完整调用地址，点「复制」直接用。

```
http://<你的地址>:8000/api/shortcut/parse?key=<key>&url=<分享链接>
```

Key 由服务端按登录账号首次自动生成并持久化，重置后旧地址立即失效。

### 2. 调用

把地址里的 `<key>` 换成设置页复制到的 Key。GET（适合快捷指令「获取 URL 内容」直接拼参数）：

```shell
curl -G 'http://127.0.0.1:8000/api/shortcut/parse' \
  --data-urlencode 'key=<key>' \
  --data-urlencode 'url=https://v.douyin.com/xxxxx/'
```

POST（适合表单或 JSON 提交）：

```shell
curl -X POST 'http://127.0.0.1:8000/api/shortcut/parse' \
  -H 'Content-Type: application/json' \
  -d '{"key":"<key>","url":"https://v.douyin.com/xxxxx/"}'
```

成功响应：

```json
{
  "code": 200,
  "success": true,
  "error_type": "success",
  "media_type": "video",
  "title": "视频标题",
  "download_url": "https://example.com/video.mp4",
  "message": "已获取下载地址",
  "headers": { "User-Agent": "Mozilla/5.0 ..." },
  "images": [{ "url": "https://example.com/1.jpg", "live_photo_url": "" }],
  "cover_url": "https://example.com/cover.jpg"
}
```

| 字段 | 说明 |
| --- | --- |
| `success` | 是否成功，快捷指令用这个分支 |
| `media_type` | `video`（有视频）或 `image`（纯图集） |
| `download_url` | 优先视频直链，纯图集时回退首张图片 |
| `images` | 仅图集返回，多图需客户端逐张保存（`download_url` 只代表首张） |
| `headers` | 下载时需要携带的请求头，为空时回退 iOS UA |
| `message` | 可直接用作弹窗文案，无需客户端再拼 |

失败响应统一带 `success: false` 与标准 `message`，`detail` 为原始异常便于排查：

| `error_type` | 含义 | 弹窗文案 |
| --- | --- | --- |
| `invalid_key`（401） | Key 不存在或已重置 | API Key 无效，请重新配置 |
| `invalid_url`（400） | 文案里提取不到链接 | 链接无效，请检查分享内容 |
| `parse_failed`（400） | 平台不支持 / 链接失效 / 无可用地址 | 解析失败，可能暂不支持该平台 |

### 3. 快捷指令搭建要点

1. 接收输入：分享表单（URL 类型）或「获取剪贴板」。
2. 「获取 URL 内容」→ 地址填调用地址，`url=` 后接上一步的分享链接（快捷指令会自动编码）。
3. 「获取字典值」取 `download_url`、`headers`、`success`、`message`。
4. `success` 为真：「获取 URL 内容」下载 `download_url`（请求头用 `headers`）→「存储到照片相簿」；纯图集遍历 `images` 逐张保存。
5. `success` 为假：用 `message` 弹「显示提醒」，不要静默结束。

> 调用地址里带 Key，等同密码，请勿外传；泄露后在设置页点「重置 API Key」即可作废旧地址。

---

## MCP 用法（AI 客户端接入）

MCP 走 **Streamable HTTP**，地址为 `/mcp`，用 URL 参数 `?key=` 认证。

Key 只在网页控制端可见：登录后进入「设置」→「MCP 服务」，页面上有两项可直接复制：

- **MCP 服务地址**：`http://<你的地址>:8000/mcp?key=<key>`
- **客户端配置**：已填好该地址的 JSON 片段，粘到客户端配置里即可

链接里已包含密钥，等同密码，请勿外传；泄露后点「重置 MCP 密钥」立即作废。暴露的工具固定为三个：`parse_share_url`、`parse_video_id`、`set_cookie`。

### 接入方式 A：`mcp-remote` 包装（Claude Desktop 等只支持 stdio 的客户端）

Claude Desktop 配置文件：

- macOS：`~/Library/Application Support/Claude/claude_desktop_config.json`
- Windows：`%APPDATA%\Claude\claude_desktop_config.json`

```json
{
  "mcpServers": {
    "parse-video": {
      "command": "npx",
      "args": ["-y", "mcp-remote", "http://127.0.0.1:8000/mcp?key=xxxxxxxx"]
    }
  }
}
```

### 接入方式 B：原生 Streamable HTTP（Cursor、Cherry Studio 等）

```json
{
  "mcpServers": {
    "parse-video": {
      "type": "http",
      "url": "http://127.0.0.1:8000/mcp?key=xxxxxxxx"
    }
  }
}
```

Cursor 配置在 `~/.cursor/mcp.json`，改完重启客户端，工具列表里出现 `parse_share_url` / `parse_video_id` / `set_cookie` 即接入成功。

### 可用工具

| 工具 | 参数 | 说明 |
| --- | --- | --- |
| `parse_share_url` | `url` | 解析分享链接或整段分享文案，返回直链、封面、标题、作者、图集 |
| `parse_video_id` | `source`、`video_id` | 按平台标识 + 视频 ID 解析，`source` 取值同 API 表格 |
| `set_cookie` | `source`、`cookie` | 写入某平台 Cookie（传空串清除），只写不读，回执仅含平台与长度 |

### 手动验证

```shell
python scripts/probe_mcp.py
# 或指定地址：MCP_BASE=http://192.168.1.10:8000 MCP_OWNER=admin python scripts/probe_mcp.py
```

脚本会依次执行 `initialize` → `tools/list` → `tools/call`，覆盖 Cookie 写入、清除和一次解析。需要在服务端本机运行（脚本直接读取 `data/api_keys.json` 里 `mcp:<用户名>` 的 Key，不走接口取 Key）。

原生 HTTP 调用也可以直接 curl，把 `key=` 换成设置页复制的值（注意同时带 `Accept: application/json, text/event-stream`，响应可能是 SSE 帧）：

```shell
curl -s -X POST 'http://127.0.0.1:8000/mcp?key=xxxxxxxx' \
  -H 'Content-Type: application/json' \
  -H 'Accept: application/json, text/event-stream' \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/list","params":{}}' | jq
```

### 安全说明

- MCP 只暴露上面 3 个工具；账号、日志、Cookie 读取接口**不会**成为 AI 可调用的工具。
- Key 按登录账号隔离（存储为 `mcp:<用户名>`），链接内含密钥，等同密码；泄露后点「重置 MCP 密钥」立即作废。
- 反向代理部署时建议设置 `PARSE_VIDEO_PUBLIC_BASE_URL`，否则生成的 MCP 链接可能带上内网 host 或 http 协议。

---

## 本地运行

```shell
uv venv && uv pip install -e ".[all]"
uvicorn parse_video_py.web:app --reload
```

或只装 CLI 依赖跑命令行解析（`serve` 需要 Web 依赖，用 `.[web]` 或 `.[all]`）：

```shell
uv pip install -e ".[cli]"
parse-video-py parse "https://v.douyin.com/xxx" --format json
parse-video-py parse "url1" "url2" "url3" --format text
parse-video-py parse -f urls.txt
echo "https://v.douyin.com/xxx" | parse-video-py parse -f -

# 启动 HTTP 服务
uv pip install -e ".[web]"
parse-video-py serve --port 8000
```

批量解析内部限并发 10，单条失败不影响其他条目。

---

## 支持平台

### 图集

| 平台 | 状态 |
| --- | --- |
| 抖音 | ✔ |
| 快手 | ✔ |
| 小红书 | ✔ |
| 皮皮虾 | ✔ |
| 微博 | ✔ |

LivePhoto：小红书、抖音。

### 视频

小红书、皮皮虾、抖音短视频、火山短视频、皮皮搞笑、快手短视频、微视短视频、西瓜视频、最右、梨视频、度小视（原全民）、逗拍、微博、绿洲、全民K歌、6 间房、美拍、新片场、好看视频、虎牙、AcFun、央视网、搜狐视频、哔哩哔哩、腾讯视频、Twitter/X。

> 建议使用 App 内的分享链接，网页版链接未做充分测试。解析失败请附带平台名称与可复现的分享链接提 issue。

---

## 数据文件

挂载目录 `/app/data` 下的内容：

| 文件 | 内容 |
| --- | --- |
| `credentials.json` | 登录账号密码（明文存储，注意目录权限） |
| `api_keys.json` | API Key（`admin` 为快捷指令，`mcp:admin` 为 MCP） |
| `platform_cookies.json` | 各平台 Cookie |
| `history.jsonl` | 解析历史（上限 200 条） |
| `events.jsonl` | 操作日志 |

会话仅存在进程内存，容器重启后需重新登录；以上文件持久化在挂载目录，重启不丢。

## 常见问题

- **登录后立刻被踢**：修改账号密码会清空全部会话，需重新登录；浏览器禁用 Cookie 也会导致登录态无法保持。
- **B 站画质偏低 / 拿不到 4K**：在设置页保存 B 站 Cookie，服务端会改走 dash 最高清晰度（需登录态，最高 4K）。
- **小红书提示「要求登录后才能查看该笔记」**：保存小红书 `web_session` Cookie 后重试。
- **Twitter/X 受保护推文读不到**：需在设置页保存 X Cookie（含 `auth_token` 与 `ct0`），仍可能因保护设置而失败。
- **调用快捷指令返回「API Key 无效」**：Key 被重置或地址里的 `key=` 复制不完整，回设置页重新复制。
- **MCP 连不上**：确认地址含 `?key=`，且客户端支持 Streamable HTTP；只支持 stdio 的客户端请用 `mcp-remote` 包装。

## 许可

MIT，沿用原参考项目 [parse-video-py](https://github.com/wujunwei928/parse-video-py)。
