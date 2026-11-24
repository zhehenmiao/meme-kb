# ✨ 每日热梗 & 新闻 · 社媒内容工作台（Meme KB v2.0）

多平台 **每日新闻 + 网络热梗双采集** → DeepSeek 结合热梗库自动撰写 **去 AI 味、有人味的社媒文章** → 提供标准 **发布队列 API** 供外部自动发布 Agent 拉取发帖并回写状态。

## 核心功能

* **17 个采集平台自由勾选**：基于 `imsyy/DailyHotApi` + 内置直连兜底，覆盖综合热搜（微博/抖音/头条/百度/澎湃/腾讯/网易）、社区梗源（B站/知乎/贴吧/虎扑/豆瓣）、科技财经（36氪/IT之家/少数派/掘金/GitHub Trending），网页「⚙️ 设置」中随时开关。
* **每日双通道采集**：一次运行同时产出 **今日精选新闻池**（带大白话摘要与吐槽切入角）+ **每日新热梗**（自动衰减防过时）。
* **2,200+ 经典热梗底库一键全量导入**：内置 `ranzevor/BilibiliMemeAtlas`、`yuboxie/chime`、`justjavac/ali-words` 三大 GitHub 开源库全量导入。
* **去 AI 味整合写稿**：勾选今日新闻 + 热梗（支持自动混入热梗库热梗与置顶神梗），支持 **小红书图文 / 公众号长文 / 抖音B站口播 / 微博即刻短评** 与 4 种活人感文风，一键生成带标题、备选标题、正文、话题标签与配图建议的成稿。
* **标准发布 Agent 队列 API**：文章支持 `草稿 (draft)` → `待发布 (ready)` → `已发布 (published)` 流转，外部发布 Agent 凭 `API_KEY` 即可自动拉取并回写发布链接。

## 外部发布 Agent 对接 API

请求头携带：`Authorization: Bearer <在网页「⚙️ 设置」中生成的 API_KEY>`

* `GET /api/articles/latest?status=ready&platform=xiaohongshu` — 拉取最新 1 篇待发布文章
* `GET /api/articles?status=ready` — 拉取全部待发布队列
* `POST /api/articles/{id}/mark-published` — 发帖完成后回写状态（Body: `{"published_url": "..."}`）
* `GET /api/news?limit=20` — 查询今日新闻池
* `GET /api/memes?q=关键词&limit=20` — 查询网络热梗库

## 部署与升级

* 首次部署见 [DEPLOY.md](./DEPLOY.md)。
* 服务器已有旧版时，执行 `git pull && docker compose up -d --build` 即可**无损平滑升级**（自动新增 `daily_news` 与 `articles` 表，原有 2,200+ 热梗与 Key 配置完整保留）。
