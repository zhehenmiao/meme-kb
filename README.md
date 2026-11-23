# 🎭 AI 漫剧热梗知识库（Meme KB）

专为 **AI 漫剧剧本台词** 打造的轻量级热梗知识库：**经典底库 + 每日全网热榜 DeepSeek 自动炼梗 + Web 管理后台 + 一键导出剧本 Prompt**。

## 核心特性

* **面向编剧的卡片结构**：每条梗包含 `梗词`、`情绪/场景标签`、`适配漫剧题材`、`一句话释义`、`漫剧示范台词`、`热度权重`。
* **自动追新梗 + 过期衰减**：内置 APScheduler 定时任务，每天自动抓取 B站/抖音/微博/知乎热榜，调用 **DeepSeek** 过滤严肃新闻、提炼有网感的梗并生成示范台词；热榜梗每日自动衰减热度，避免写出过期烂梗。
* **零外部 CDN 依赖的 Web 后台**：打开浏览器即用，支持按情绪/题材搜索、置顶神梗、屏蔽尬梗、DeepSeek 一键补全台词、一键导出剧本 Prompt、导入 GitHub CHIME 经典底库。
* **集成 4 个高星/实用 GitHub 开源项目**：
  * `imsyy/DailyHotApi`（Docker Compose 伴生容器，稳定抓取全网热榜）
  * `ranzevor/BilibiliMemeAtlas`（一键导入 B站/二次元/弹幕热梗）
  * `yuboxie/chime`（一键导入中文网络热梗数据集）
  * `justjavac/ali-words`（一键导入大厂黑话词汇表）
* **极简部署**：Docker Compose 一键拉起，详细步骤见 [DEPLOY.md](./DEPLOY.md)。

## 常用 API（供 AI 写剧本直接调用）

所有接口支持 `Authorization: Bearer <ADMIN_PASSWORD 或 API_KEY>` 鉴权：

* `GET /api/health` — 健康检查（免鉴权）
* `GET /api/memes?scene=吐槽无语&genre=修仙玄幻&limit=20` — 按情绪场景和漫剧题材查梗
* `GET /api/export/prompt?scene=装逼打脸&genre=末世爽剧&limit=20` — **直接返回 Markdown 格式的漫剧热梗 Prompt 素材**
* `POST /api/tasks/scrape` — 手动触发一次热榜抓取 + DeepSeek 炼梗
* `POST /api/memes/ai-fill` — 输入一个梗词，让 DeepSeek 自动补全场景标签和漫剧示范台词

## 搭配 Antigravity 写漫剧剧本的推荐用法

部署完成后，以后在这里写剧本时，你可以直接说：
> 「帮我写一集 2 分钟的沙雕修仙漫剧，先去我服务器 `http://<你的IP>:8080/api/export/prompt?genre=修仙玄幻` 捞最新热梗，台词按两步法自然埋 2~3 个梗。」

或者直接在 Web 后台点击 **「📋 导出剧本 Prompt」** 一键复制粘贴过来即可！
