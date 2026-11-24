# AI 漫剧热梗知识库（Meme KB）Linux 服务器部署手册

本手册面向**运维人员或服务器管理 Agent**，按步骤执行即可在 Linux 服务器上完成部署与验收。

---

## 0. 环境要求

* **操作系统**：Linux（Ubuntu / Debian / CentOS / Rocky 等均可）
* **推荐方式**：Docker + Docker Compose（v2）
* **备选方式**：Python 3.10+ 直接运行
* **网络要求**：
  * 可访问 `https://api.deepseek.com`（用于每日自动炼梗）
  * 可访问 B站 / 抖音 / 微博 / 知乎热榜接口（国内服务器直连即可）
* **磁盘与内存**：1 核 1G 以上即可流畅运行，SQLite 数据文件存放在 `./data/meme_kb.db`。

---

## 1. 方式一：Docker Compose 一键部署（推荐）

### 步骤 1：上传项目目录到服务器
将整个 `meme-kb` 文件夹放到服务器目标目录，例如 `/opt/meme-kb`：

```bash
cd /opt/meme-kb
```

### 步骤 2：配置 `.env` 环境变量
```bash
cp .env.example .env
```

编辑 `.env`，**必须填写/修改以下两项**：
* `LLM_API_KEY`：填入你的 DeepSeek API Key（`sk-...`）
* `ADMIN_PASSWORD`：修改为你自己的 Web 管理后台密码（默认 `meme2026`）

> 如需修改对外端口，改 `PORT=8080` 为其他端口（如 `8899`）。

### 步骤 3：构建并启动容器
> 本配置已自动编排两个容器：`meme-kb`（主服务）和开源项目 **`imsyy/DailyHotApi`**（全网热榜抓取服务，无需额外暴露公网端口，仅供内部调用；即使它异常也会自动降级为内置直连抓取）。

```bash
docker compose up -d --build
```

### 步骤 4：验收部署结果
```bash
# 1. 检查容器状态（应为 Up / healthy）
docker compose ps

# 2. 检查健康接口（应返回 {"status":"ok","service":"meme-kb"}）
curl -fsS http://127.0.0.1:8080/api/health

# 3. 检查启动日志
docker compose logs --tail=30 meme-kb
```

### 步骤 5：公网访问配置（推荐 Cloudflare Tunnel）

> `docker-compose.yml` 默认仅绑定 `127.0.0.1:8080`，不会直接暴露服务器公网端口，非常安全。

#### 方案 A：Cloudflare Tunnel（`cloudflared`）映射公网（推荐）
1. 确保 `.env` 中已设置强密码 `ADMIN_PASSWORD`，且**未开启** `DISABLE_AUTH=true`。
2. 在 Cloudflare Zero Trust → Networks → Tunnels 中新增一条 Public Hostname：
   * **Subdomain / Domain**：例如 `meme.cgzhm.top`（或直接使用主域名 `cgzhm.top`）
   * **Service Type**：`HTTP`
   * **URL**：
     * 若 `cloudflared` 运行在宿主机：填 `127.0.0.1:8080`
     * 若 `cloudflared` 运行在同一 Docker 网络：填 `meme-kb:8080`
3. 无需放行任何服务器入站防火墙端口；且长耗时任务（抓热榜炼梗 / 导入 GitHub 底库）已全部改为**后台异步执行 + 前端轮询**，不会触发 Cloudflare 100 秒 `524 Timeout`。
4. 部署完成后，无需再登服务器改 `.env`：直接打开 `https://meme.cgzhm.top`，点击右上角 **「⚙️ 设置」** 即可在线填写/更换 DeepSeek API Key、测试连通性、设置 AI 只读 `API_KEY` 与定时任务时间（自动持久化到 `./data/meme_kb.db`）。
5. （可选加固）可在 Cloudflare Zero Trust → Access 中为该域名叠加一层邮箱白名单验证。

#### 方案 B：直接通过服务器公网 IP 访问
如需不用反代/CF 直接通过 `http://<公网IP>:8080` 访问，在 `.env` 中设置 `BIND_HOST=0.0.0.0`，然后重启容器并放行防火墙：
* UFW（Ubuntu/Debian）：`sudo ufw allow 8080/tcp`
* Firewalld（CentOS/Rocky）：`sudo firewall-cmd --permanent --add-port=8080/tcp && sudo firewall-cmd --reload`
* 云服务器控制台安全组放行 `8080/tcp`。

---

## 2. 方式二：Python 直接部署（不使用 Docker）

```bash
cd /opt/meme-kb
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
# 编辑 .env 填入 LLM_API_KEY 与 ADMIN_PASSWORD

# 启动服务（生产环境建议配合 systemd 或 tmux/supervisor 后台运行）
uvicorn app.main:app --host 0.0.0.0 --port 8080
```

### 可选：systemd 守护进程配置
创建 `/etc/systemd/system/meme-kb.service`：

```ini
[Unit]
Description=AI Comic Drama Meme KB
After=network.target

[Service]
Type=simple
WorkingDirectory=/opt/meme-kb
EnvironmentFile=/opt/meme-kb/.env
ExecStart=/opt/meme-kb/.venv/bin/uvicorn app.main:app --host 0.0.0.0 --port 8080
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
```

启用服务：
```bash
sudo systemctl daemon-reload
sudo systemctl enable --now meme-kb
sudo systemctl status meme-kb
```

---

## 3. 可选：Nginx 反向代理配置（域名 + HTTPS）

```nginx
server {
    listen 80;
    server_name meme.yourdomain.com;

    location / {
        proxy_pass http://127.0.0.1:8080;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_read_timeout 120s;
    }
}
```
> 注意：`proxy_read_timeout 120s` 很重要，因为手动点击「立即抓热榜炼梗」需要等待抓取 + DeepSeek 推理（通常 15~40 秒）。

---

## 4. 部署后首次使用检查清单

1. 浏览器访问 `http://<服务器IP>:8080`，输入 `ADMIN_PASSWORD` 登录。
2. 首次启动会自动注入 **20 条精选漫剧种子热梗**，页面立即可见。
3. 确认右上角卡片显示 `✅ deepseek-chat`。
4. 点击 **「🔥 立即抓热榜炼梗」** 测试一次实时抓取与 DeepSeek 提炼（结果和日志可在「📜 日志 / 导入底库」查看）。
5. 在「📜 日志 / 导入底库」中，可一键导入三大 GitHub 开源经典底库（均内置国内镜像加速兜底）：
   * **📺 BilibiliMemeAtlas**（B站 / 二次元 / 弹幕热梗）
   * **📥 CHIME**（1,400+ 条中文全网经典热梗）
   * **💼 ali-words**（互联网大厂黑话，极适合反差玩梗）

---

## 5. 海外服务器协同抓取（可选，解决国内服务器无法直连海外科技站）

如果主服务器在国内，无法直连 Hacker News / TechCrunch / The Verge / Product Hunt / Hugging Face：

1. 在主服务器网页的 **「📡 采集平台」** 中，取消勾选「海外科技AI」分组，让主服务器只负责抓国内热搜和热梗。
2. 将仓库中的单文件脚本 **`scripts/overseas_worker.py`** 复制到你的**海外 Linux 服务器**（**纯 Python 3 标准库实现，零第三方依赖，无需 `pip install`**）。
3. 在海外服务器测试运行一次：
   ```bash
   python3 overseas_worker.py \
     --target https://meme.cgzhm.top \
     --api-key <主服务器「⚙️ 设置」里生成的 API_KEY>
   ```
   主服务器收到海外线索后，会自动在后台调用 DeepSeek 翻译汉化并入库到「📰 每日新闻池」（可在网页日志中看到 `[remote_ingest]` 记录）。
4. 在海外服务器配置 `crontab -e` 每天定时推送（例如每天北京时间 09:20，即 UTC 01:20）：
   ```cron
   20 1 * * * /usr/bin/python3 /opt/overseas_worker.py --target https://meme.cgzhm.top --api-key <你的API_KEY> >> /var/log/overseas_worker.log 2>&1
   ```

---

## 6. 数据备份与升级

* **备份**：所有数据都在 `./data/meme_kb.db` 单文件中，定期复制该文件即可完成全量备份。
* **升级代码**：替换 `app/` 目录后执行 `docker compose up -d --build`，`./data` 挂载卷数据不会丢失。
