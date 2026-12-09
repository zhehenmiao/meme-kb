# 🔥 Meme KB — 每日热梗 & 新闻 · 社媒内容与网文热梗中台

一套轻量级、可独立部署的 **多平台热点新闻 + 中文网络热梗知识库与内容工作台**（FastAPI + SQLite + 单页 Web UI）。

它同时服务于两大自动化场景：
1. **社媒内容生产**：每日采集多平台热榜新闻与新梗 → 结合 DeepSeek 去 AI 味整合写稿 + 渲染配图 → 输出标准发布队列给社媒发布 Agent。
2. **网文创作热梗中台**：与 [fanqie-novel-studio](https://github.com/zhehenmiao/fanqie-novel-studio) 联动，为 AI 写稿 Agent 提供经过语义清洗的「网文可用表达梗」、作者置顶精选梗与跨会话可复用的 **AI 吃透笔记（`study_note`）**。

```mermaid
flowchart LR
    A["17+ 热榜平台<br/>DailyHotApi / 直连兜底"] --> C["SQLite 持久化 + DeepSeek 提炼分类"]
    B["经典梗底库<br/>cnmeme.wiki + BilibiliMemeAtlas"] --> C
    O["海外科技热点 Worker<br/>(可选异步投喂)"] --> C
    C --> D["Web 内容工作台<br/>写稿队列 / 新闻池 / 热梗库 / 归档"]
    C --> E["社媒发布 Agent API<br/>draft → ready → published"]
    C --> F["网文创作工作台联动<br/>置顶梗 + study_note 研习回写"]
```

---

## 🖥️ 网站界面与功能模块介绍

登录 Web 后台后，顶部统计卡片与四大主标签页构成完整内容流水线：

### 1. ✍️ 整合写稿 & 发布队列（主工作台）
- **新闻 + 热梗自由混搭**：勾选今日热点新闻与热梗库素材（支持自动混入置顶神梗），按 **小红书图文 / 公众号长文 / 抖音 B 站口播 / 微博即刻短评** 与多种活人感文风一键成稿。
- **标题优选与配图渲染**：生成主标题 + 多组备选标题随时切换；内置封面/配图渲染与水印署名，支持单图直下或 `images.zip` 一键打包。
- **发布状态流转**：支持 `draft（草稿）` → `ready（待发布）` → `published（已发布）` 管理与在线润色排版。

### 2. 📰 每日新闻池
- **17+ 平台自由开关**：覆盖综合热搜（微博、抖音、头条、百度、澎湃、腾讯、网易）、社区梗源（B 站、知乎、贴吧、虎扑、豆瓣）、科技财经（36 氪、IT 之家、少数派、掘金、GitHub Trending），均可在「⚙️ 设置」随时勾选。
- **智能选材与海外投喂**：内置 `smart-pick` 筛选高互动热点，并支持外部 `overseas_worker.py` 定时推送海外科技/AI 热点，也支持手动录入。

### 3. 🔥 网络热梗库（社媒 & 网文双适配）
- **经典底库 + 每日新梗双轨**：支持一键同步 `cnmeme.wiki` 与 `BilibiliMemeAtlas` 经典热梗，叠加每日热榜提炼新梗；热榜新梗每日按规则自动衰减热度，避免过时老梗长期霸榜。
- **网文可用性精细分级**：将词条区分为 `expression`（网文可用表达梗）与 `news_event`（新闻/热搜事件），并标注适用网文题材、冲突场景与风险等级。
- **置顶精选 + 📚 AI 吃透笔记（`study_note`）**：作者可置顶近期想用的好梗；写稿 Agent 首次联网吃透出处/笑点/用法后通过 API 回写 `study_note` 供后续跨会话永久复用，页面支持查看、手动编辑及「🔄 清空重学」。

### 4. 🗓️ 历史归档 & ⚙️ 系统配置
- **历史归档**：按日期回溯过往每日新闻池与热梗快照，支持一键执行归档与数据库维护任务。
- **在线系统配置**：无需反复修改服务器 `.env`，在网页「⚙️ 设置」即可配置 DeepSeek/OpenAI 兼容接口与连通性测试、采集平台开关、每日定时抓取时间（Asia/Shanghai）、Webhook 通知、配图水印署名及外部 Agent 专用 `API_KEY`。

---

## 🔌 外部 Agent 对接 API 速查

请求头携带：`Authorization: Bearer <API_KEY>`（在网页「⚙️ 设置」中配置）

| 接口 | 用途 |
| :--- | :--- |
| `GET /api/articles/latest?status=ready&platform=xiaohongshu` | 拉取最新 1 篇待发布社媒文章 |
| `GET /api/articles?status=ready` | 拉取全部待发布队列 |
| `GET /api/articles/{id}/images.zip` | 打包下载文章全部配图 |
| `POST /api/articles/{id}/mark-published` | 回写已发布状态与发布链接 `{"published_url": "..."}` |
| `GET /api/news?limit=20` / `GET /api/news/smart-pick` | 查询今日新闻池 / 智能推荐热点 |
| `GET /api/memes?q=关键词&limit=20` | 查询网络热梗库（支持按类别/题材/场景/置顶筛选） |
| `PATCH /api/memes/{id}/study-note` | 写稿 Agent 回写置顶梗的 `study_note` 吃透笔记 |
| `POST /api/ingest/topics` | 海外热点 Worker 异步投喂话题接口 |

---

## 🚀 快速部署

### 方式一：Docker Compose（推荐）

```bash
git clone https://github.com/zhehenmiao/meme-kb.git
cd meme-kb
cp .env.example .env
# 编辑 .env，务必修改 ADMIN_PASSWORD 与 LLM_API_KEY
nano .env

docker compose up -d --build
```

默认监听 `127.0.0.1:8080`，推荐配合 Cloudflare Tunnel 或 Nginx 反向代理至你的域名（如 `https://meme.example.com`）。详细步骤与定时抓取说明见 [DEPLOY.md](./DEPLOY.md)。

### 方式二：本地开发与测试

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate  |  Linux/macOS: source .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --host 127.0.0.1 --port 8080 --reload

# 运行单元测试
pytest -q
```

### 平滑升级

```bash
git pull && docker compose up -d --build
```

启动时自动执行 SQLite 幂等迁移，已有热梗库、置顶笔记与后台配置均无损保留。

---

## 🔗 配套生态

- **[fanqie-novel-studio](https://github.com/zhehenmiao/fanqie-novel-studio)**：番茄 AI 网文创作工作台，原生对接本仓库作为热梗中台与 AI 梗库学习回写后端。
