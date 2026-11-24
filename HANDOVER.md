# 📘 全链路交接指南：每日热梗 & 新闻 · 社媒自动化内容工作台

> **适用对象**：服务器运维 Agent / 海外节点运维 / 下游社媒发布 Agent / 项目维护者  
> **GitHub 仓库**：`https://github.com/zhehenmiao/meme-kb.git`  
> **公网访问域名**：`https://meme.cgzhm.top`（或你通过 Cloudflare Tunnel 绑定的 `cgzhm.top` 子域名）

---

## 一、系统整体架构（一图看懂）

```text
[海外 Linux VPS]  (每天 09:15 北京时间)
  └─ scripts/overseas_worker.py (纯标准库，零依赖)
       抓 Hacker News / TechCrunch / The Verge / Product Hunt / Ars Technica / HF AI论文 / arXiv
       └─ HTTPS POST ──► https://meme.cgzhm.top/api/ingest/topics (Bearer API_KEY)
                                    │
                                    ▼
[国内主服务器 (16G Linux + Docker)]  (每天 09:30 北京时间)
  ├─ imsyy/DailyHotApi (伴生容器，内部 6688 端口)
  └─ meme-kb (主容器，仅绑定 127.0.0.1:8080，由 Cloudflare Tunnel 映射公网)
       ├─ 双通道采集：国内热搜 + 接收的海外科技新闻 ──► DeepSeek 自动翻译提炼
       ├─ 存储：SQLite (/app/data/meme_kb.db) + PNG 配图 (/app/data/media/*.png)
       ├─ 自动防重：已写过的新闻自动标记「已入稿」，跳过重复热点
       ├─ 三平台差异化自动写稿 + 自动配图 + 自动富文本排版：
       │    ├─ 📕 小红书 (xiaohongshu)：吃瓜/饭圈/生活热事（不含科技）+ 900~1250字 + 3:4 轮播 PNG
       │    ├─ 💬 公众号 (wechat)：AI科技 + 重磅热新闻 + 1200~1800字 + 微信全内联 HTML（图文混排）+ 16:9 封面
       │    └─ 🗞️ 今日头条 (toutiao)：全板块各取精华 + 1000~1500字 + 头条清爽 HTML（图文混排）+ 16:9 封面
       ├─ 🔔 Webhook 通知：出稿后自动发消息提醒到你手机（飞书/钉钉/企业微信/Server酱）
       └─ 📤 标准发布队列 API (/api/articles/latest?status=ready)
                                    │
                                    ▼
[下游社媒发布 Agent] (小红书 / 公众号 / 今日头条自动发帖机器人)
  ├─ 1. GET  /api/articles/latest?status=ready&platform=<平台>
  ├─ 2. 下载 images 里的 PNG 配图，按各平台规则上传并发布文章
  └─ 3. POST /api/articles/{id}/mark-published 回写发布链接，防重复发帖
```

---

## 二、主服务器部署与安装（给管主服务器的 Agent）

### 1. 拉取代码并配置环境变量
```bash
git clone https://github.com/zhehenmiao/meme-kb.git /opt/meme-kb
cd /opt/meme-kb
cp .env.example .env
```

编辑 `.env`（**必须修改 `ADMIN_PASSWORD`**，其余保持默认，DeepSeek Key 可在网页在线填）：
```env
BIND_HOST=127.0.0.1
PORT=8080
ADMIN_PASSWORD=请替换为高强度管理员密码
LLM_BASE_URL=https://api.deepseek.com
LLM_MODEL=deepseek-chat
ENABLE_SCHEDULER=true
SCRAPE_CRON_HOUR=9
SCRAPE_CRON_MINUTE=30
```

> **可选迁移本地已有数据**：如果希望直接继承本地已导入的 2,200+ 热梗和置顶记录，把本地 `data/meme_kb.db` 复制到服务器 `/opt/meme-kb/data/meme_kb.db` 即可。

### 2. 启动 Docker 容器并验收
```bash
docker compose up -d --build
docker compose ps
curl -fsS http://127.0.0.1:8080/api/health
# 预期返回：{"status":"ok","service":"meme-kb","version":"2.0.0"}
```
> 说明：`Dockerfile` 已自动安装 `Pillow` 与 **思源黑体（`fonts-noto-cjk` 含真粗体）**，无需额外配置即可高清渲染杂志风中文 PNG 配图。

### 3. 配置 Cloudflare Tunnel 映射公网
1. 主站默认只监听 `127.0.0.1:8080`，**无需开放服务器公网入站端口**。
2. 在 Cloudflare Zero Trust → Tunnels 添加 Public Hostname：
   * **Domain**：`meme.cgzhm.top`
   * **Service**：`HTTP` → `127.0.0.1:8080`（若 `cloudflared` 在同一 Docker 网络则填 `meme-kb:8080`）
3. 浏览器打开 `https://meme.cgzhm.top`，用 `ADMIN_PASSWORD` 登录。

### 4. 网页端首次初始化（3 分钟搞定）
登录 `https://meme.cgzhm.top` 后：
1. 点击右上角 **「📜 日志 / 底库导入」** → 点击 **「⚡ 一键全量导入三大 GitHub 底库」**（拉取 B站热梗 + CHIME + 大厂黑话，共 2,200+ 条）。
2. 点击右上角 **「⚙️ 设置」**：
   * **采集平台**：如果主服务器在国内无法直连海外，**取消勾选「海外科技AI」分组**（交给海外节点负责），保留国内热搜/社区/科技平台。
   * **DeepSeek API Key**：填入你的 `sk-...`，点 **「🔌 保存并测试 Key 连通性」** 确认返回绿色成功提示。
   * **全自动每日流水线**：
     * **每日定时采集时间点**：支持多轮采集（默认 `08:30, 12:30, 18:30`，早中晚各扫一次热榜去重攒料，避免漏掉下午/晚上的大事件）；
     * **自动归档与 3 天防重**：每轮采集自动把前一天过期旧闻和已发布文章归档进 **「📅 日期归档库」**，并把近 3 天报道过的事件喂给 DeepSeek 做语义避重，绝不重复写旧闻；
     * **延迟出稿**：勾选「每日定时采集后自动生成三平台文章」，设置 **隔 N 分钟（如 5~10 分钟）后再出稿**，推荐勾选「仅在当天最后一轮采集后出稿」；
     * 想**人工审一眼再发**：不勾选「直接设为待发布 Ready」；想**全自动无人值守**：勾选之。
   * **手机出稿通知（可选）**：填入飞书/钉钉/企业微信/Server酱 Webhook，点 **「📨 测试通知」** 确认手机收到提醒。
   * **外部发布 Agent 专用 `API_KEY`**：点 **「🎲 随机生成」**，记下这串 `mkb_...` 密钥，点击 **「保存全部配置」**。

---

## 三、海外服务器协同抓取脚本安装（给管海外 VPS 的 Agent）

如果主服务器在国内，建议把海外科技/AI 抓取交给一台海外 Linux VPS（**纯 Python 3 标准库，零依赖，无需 `pip install`**）。

### 1. 上传单文件脚本
将仓库里的 `scripts/overseas_worker.py` 复制到海外服务器的 `/opt/overseas_worker.py`。

### 2. 手动测试抓取与上报
```bash
# 先试跑抓数（不上传）
python3 /opt/overseas_worker.py --dry-run

# 正式推送到主服务器（替换为你在网页「⚙️ 设置」生成的 API_KEY）
python3 /opt/overseas_worker.py \
  --target https://meme.cgzhm.top \
  --api-key mkb_你的API_KEY \
  --platforms hackernews,techcrunch,theverge,producthunt,arstechnica,hf-papers \
  --label "海外采集节点"
```
> 如需同时采集原始 `arXiv AI` 论文，在 `--platforms` 末尾加上 `,arxiv-ai` 即可。

### 3. 配置海外节点每日定时推送（错峰安排在主站采集前 15 分钟）
执行 `crontab -e` 添加（假设海外服务器系统时区为 UTC，北京时间 09:15 = UTC 01:15）：
```cron
15 1 * * * /usr/bin/python3 /opt/overseas_worker.py --target https://meme.cgzhm.top --api-key mkb_你的API_KEY --platforms hackernews,techcrunch,theverge,producthunt,arstechnica,hf-papers >> /var/log/overseas_worker.log 2>&1
```
主站收到后会立即在后台调用 DeepSeek 自动汉化入库到「📰 每日新闻池」，随后 09:30 主站采完国内热点就会把国内外新闻合并写稿！

---

## 四、下游社媒发布 Agent 对接指南（拉稿 + 下载配图 + 上传 + 回写）

把本节直接交给负责自动发帖的 **下游发布 Agent** 即可完成对接。

### 鉴权方式
所有接口在 HTTP Header 中携带：
```http
Authorization: Bearer <API_KEY>
```
> 安全边界：该 `API_KEY` 仅允许读取文章/新闻/热梗、下载配图、上报海外线索以及回写文章「已发布」状态，**无法修改系统设置或删除数据**。

---

### 核心发布闭环（3 步）

#### 第 1 步：拉取对应平台的最新待发布文章
```http
GET https://meme.cgzhm.top/api/articles/latest?status=ready&platform=xiaohongshu
```
`platform` 取值：`xiaohongshu`（小红书） | `wechat`（公众号） | `toutiao`（今日头条）

返回示例：
```json
{
  "ok": true,
  "has_article": true,
  "item": {
    "id": 12,
    "article_date": "2026-11-24",
    "platform": "wechat",
    "theme": "ba_sky",
    "title": "黄仁勋辞职11天被全票请回，英伟达暴涨背后发生了什么？",
    "alt_titles": ["备选标题1", "备选标题2", "备选标题3"],
    "content": "## 一、黄仁勋复职...\n正文 Markdown...",
    "html_content": "<section style=\"...\">已排好版的内联富文本 HTML（含正文配图 <img>）</section>",
    "tags": ["AI科技", "英伟达", "今日热点"],
    "images": [
      "/api/media/art_12_0_cover.png",
      "/api/media/art_12_1_slide.png",
      "/api/media/art_12_2_slide.png"
    ],
    "cover_prompt": "...",
    "status": "ready"
  }
}
```
> 若 `has_article` 为 `false`，说明当前没有待发文章，直接结束本轮轮询即可。

#### 第 2 步：按三大平台规则分别上传发布

| 平台 (`platform`) | 正文取哪个字段 | 配图怎么处理 |
| :--- | :--- | :--- |
| **📕 小红书 (`xiaohongshu`)** | **`content`**（纯文本+Emoji）+ 末尾拼接 `tags`（`#标签1 #标签2`）<br/>⚠️ **不要用 `html_content`** | 依次下载 `images` 全部 PNG（共 4~5 张 1080×1440 3:4 竖图，第 1 张为封面），按顺序作为小红书多图轮播上传 |
| **💬 微信公众号 (`wechat`)** | **`html_content`**（100% 微信安全内联样式 HTML） | 1. 下载 `images[0]`（1280×720 封面）调微信 `material/add_material` 拿 `thumb_media_id`；<br/>2. 下载 `images[1:]` 调微信 `media/uploadimg` 拿微信官方 `mmbiz.qpic.cn` URL，替换掉 `html_content` 中的 `/api/media/...`；<br/>3. 调微信 `draft/add` 推送到草稿箱（或自动发布） |
| **🗞️ 今日头条 (`toutiao`)** | **`html_content`**（头条清爽语义 HTML） | 下载 `images[0]` 作为头条封面，将 `images[1:]` 上传到头条图床替换 `html_content` 中对应 `<img>` 后发布（或粘贴富文本至编辑器） |

> 完整图片下载地址：`https://meme.cgzhm.top` + `images[i]`（免鉴权直下 PNG，也支持 `GET /api/articles/{id}/images.zip` 一次打包下载）。

#### 第 3 步：发布成功后回写状态（防止重复发布！）
```http
POST https://meme.cgzhm.top/api/articles/12/mark-published
Authorization: Bearer <API_KEY>
Content-Type: application/json

{
  "published_url": "https://mp.weixin.qq.com/s/xxxxxx"
}
```

---

### 下游发布 Agent 参考 Python 代码模板

```python
import os
import requests

BASE_URL = "https://meme.cgzhm.top"
API_KEY = os.environ["MEME_KB_API_KEY"]
HEADERS = {"Authorization": f"Bearer {API_KEY}"}

def fetch_and_publish(platform: str):
    # 1. 拉取待发布文章
    r = requests.get(
        f"{BASE_URL}/api/articles/latest",
        params={"status": "ready", "platform": platform},
        headers=HEADERS,
        timeout=20,
    )
    r.raise_for_status()
    data = r.json()
    if not data.get("has_article"):
        print(f"[{platform}] 暂无待发布文章")
        return

    art = data["item"]
    art_id = art["id"]

    # 2. 下载全部配图到本地临时目录
    local_images = []
    for idx, img_path in enumerate(art.get("images") or []):
        img_url = f"{BASE_URL}{img_path}"
        img_bytes = requests.get(img_url, timeout=30).content
        local_file = f"/tmp/art_{art_id}_{idx}.png"
        with open(local_file, "wb") as f:
            f.write(img_bytes)
        local_images.append((img_path, local_file))

    # 3. 组装平台发布内容
    if platform == "xiaohongshu":
        tags_text = " ".join(f"#{t}" for t in art.get("tags") or [])
        body = f"{art['content']}\n\n{tags_text}".strip()
        # TODO: 调用你的小红书发布工具 publish_xhs(title=art["title"], body=body, images=[f for _, f in local_images])
        published_url = ""
    elif platform == "wechat":
        html_body = art["html_content"]
        # TODO: 将 local_images[0] 上传为封面 thumb_media_id；
        # 将 local_images[1:] 上传微信图文图片接口，把 html_body 里的 img_path 替换为 mmbiz URL；
        # 然后调用微信草稿箱接口 draft/add
        published_url = ""
    else:  # toutiao
        html_body = art["html_content"]
        # TODO: 上传配图并替换 html_body 里的 img_path，调用头条发文接口
        published_url = ""

    # 4. 发布成功后回写状态，防止重复发帖
    requests.post(
        f"{BASE_URL}/api/articles/{art_id}/mark-published",
        headers=HEADERS,
        json={"published_url": published_url},
        timeout=20,
    ).raise_for_status()
    print(f"[{platform}] 已发布并回写文章 #{art_id}: {art['title']}")
```

---

## 五、日常运维：升级与数据备份

* **无损升级代码**（数据库自动热迁移，热梗/新闻/文章/Key 全部保留）：
  ```bash
  cd /opt/meme-kb
  git pull && docker compose up -d --build
  ```
* **全量数据备份**：定期备份 `/opt/meme-kb/data/meme_kb.db` 单文件即可（配图在 `/opt/meme-kb/data/media/`，即使丢失也可在网页点「🎨 重绘配图」随时秒恢复）。
* **常用排查命令**：
  ```bash
  docker compose logs --tail=100 meme-kb
  docker compose logs --tail=50 dailyhot-api
  ```
