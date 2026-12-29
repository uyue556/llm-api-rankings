# API Ledger · 全球大模型 API 调用量排行榜

一个可每周更新的单页数据看板：以 OpenRouter 公开路由数据为样本，展示大模型 API 的调用请求、Token 处理量、厂商份额、单次调用强度与涨跌流向。

- **在线页面（GitHub Pages）**：https://uyue556.github.io/llm-api-rankings/
- **手动刷新入口（GitHub Actions）**：https://github.com/uyue556/llm-api-rankings/actions/workflows/deploy.yml
- **Serverless 刷新 API（组件 C）**：https://api-ledger-refresh.app.workbuddy.host/?sharecode=6TKEWJVDRT
- **数据快照 JSON**：https://uyue556.github.io/llm-api-rankings/data/snapshot.json

## 怎么更新

页面是纯静态的，顶部目录栏右侧的 **「GitHub 更新 ↗」** 按钮会打开上面的 Actions 工作流页面，而不是在浏览器里直接刷新。

1. 打开 Actions 页面，点击右上角 **Run workflow → Run workflow**（需要仓库写权限）。
2. 等待约 1 分钟，工作流会抓取 OpenRouter 数据、做双通道校验、重建页面并部署到 Pages。
3. 回到在线页面刷新即可看到新数据；页面上的「更新于」就是本次重建时间。

自动更新：工作流已设置每周一 **09:30（北京时间）** 自动运行（GitHub cron：`30 1 * * 1`，UTC）。GitHub 的定时任务可能有几分钟延迟；公开仓库若连续 60 天无活动，定时任务会被 GitHub 暂停，手动运行一次即可恢复。

> 公开访客可以查看 Actions 记录，但只有仓库所有者 / 协作者能触发 `Run workflow`。

## 两个组件如何配合

| 组件 | 位置 | 作用 |
| --- | --- | --- |
| **B. Pages + Actions** | `.github/workflows/deploy.yml`、`ranking-refresh/`、根目录 HTML | 每次运行（手动 / 每周定时 / push 到 main）都先执行 `refresh.py` 抓取并校验，再重建页面并部署到 GitHub Pages |
| **C. Serverless 刷新 API** | `cloud-backend/` | 独立部署的单端口 HTTP 服务，按请求携带自己的 OpenRouter Key，返回最新快照 JSON；不存 Key、不改 Pages |

页面按钮按约定只指向 Actions；C 不作为页面按钮的后端，而是给脚本、自动化或其他系统调用的刷新接口。

### C 接口速览

```bash
curl -X POST "https://api-ledger-refresh.app.workbuddy.host/api/refresh?sharecode=6TKEWJVDRT" \
  -H "X-OpenRouter-Key: $OPENROUTER_API_KEY" \
  -H "Accept: application/json"
```

- 成功返回 `{ok:true, data_date, issue, summary, checks, snapshot}`。
- 缺 Key / Key 无效返回 `401`；限流 `429`（6 次/分钟/客户端）；上游异常或校验不一致返回 `502`。
- Key 只在该次请求的内存中使用，不落盘、不进日志、不回显。
- 详细说明见 [`cloud-backend/README.md`](cloud-backend/README.md)。

## 工作流做了什么

`.github/workflows/deploy.yml`：

1. **Checkout + Python 3.13**
2. 用仓库 Secret `OPENROUTER_API_KEY` 运行 `python ranking-refresh/refresh.py`（手动、定时、push 都执行，保证线上数据不会被旧提交回退）
3. 校验生成的 HTML 已注入快照和 Actions 链接、无残留占位符
4. 组装 `_site/`：`index.html`、`data/snapshot.json`、`data/status.json`、`history/*.json`、`.nojekyll`
5. 上传 Pages artifact 并部署

`push` 到 `main`、`workflow_dispatch`、每周定时都会执行完整刷新，因此线上页面始终来自同一次运行的新数据。

## 数据口径与校验

- **模型周榜**：公开榜单页周榜，取周 Token 量最高的 20 款模型；Token、调用请求数 `count`、Token 环比 `change` 均来自同一份页面数据。
- **官方 Data API 校验**：`rankings-daily?period=day` 拉最近 7 个完整 UTC 日并与页面 Token 对比；`app-rankings` 拉近 7 天应用榜。`period=week` 是 ISO 周分桶，不等于页面滚动 7 天口径。
- **已知差异**：`rankings-daily` 只含每日 Top 50，部分模型某些天不在榜内，官方 7 天汇总可能偏低；带 BYOK 计入上限的模型页面 Token 可能略低于官方。当前快照 Token 校验 19/20 一致，Hy4.1 flash 为 BYOK 口径差异（页面 18.20T / 官方 18.69T）。
- **失败策略**：关键通道异常或非口径差异超过阈值时，`refresh.py` 报错退出，工作流失败，Pages 保持上一版；不会写入半成品。
- **样本边界**：仅 OpenRouter 公开路由流量，不含厂商直连 API 与私有流量，不代表全球全量调用。

## 仓库结构

```text
.
├─ .github/workflows/deploy.yml     # 手动 / 每周刷新 + Pages 部署
├─ global-llm-api-ranking.html      # 本地生成/兜底页面（每次部署前都会在 Actions 中重新生成）
├─ ranking-refresh/
│  ├─ refresh.py                    # 双通道抓取、校验、生成页面
│  ├─ template.html                 # 页面模板（快照与 Actions 链接占位符）
│  ├─ data/snapshot.json            # 当前快照
│  ├─ data/status.json              # 最近一次刷新结果
│  └─ history/YYYY-MM-DD.json       # 按数据日期归档
└─ cloud-backend/
   ├─ server.py                     # 组件 C：Serverless 刷新 API
   ├─ engine.py                     # refresh.py 的独立副本（供 C 使用）
   └─ README.md
```

## 本地运行

```bash
# 1) 仅重新抓取并生成页面（读取环境变量 OPENROUTER_API_KEY）
OPENROUTER_API_KEY=sk-or-v1-... python ranking-refresh/refresh.py

# 2) 只做抓取与校验，不写任何文件
OPENROUTER_API_KEY=sk-or-v1-... python ranking-refresh/refresh.py --check

# 3) 本地起一个静态预览服务
python -m http.server 8000
# 打开 http://127.0.0.1:8000/global-llm-api-ranking.html
```

Windows PowerShell 可用 `$env:OPENROUTER_API_KEY="..."` 与 `py -3 ranking-refresh\refresh.py`。

## Secrets 与安全

- GitHub 仓库只保存一个 Secret：`OPENROUTER_API_KEY`（Settings → Secrets and variables → Actions）。工作流通过环境变量注入，不写进文件、页面或日志。
- 本仓库不含任何 Key；`.gitignore` 排除了 `.env`、`credentials.env`、日志与本地缓存。
- 组件 C 不保存 Key：调用方每次在 `X-OpenRouter-Key` 请求头中提供自己的 Key。
- 如果 Key 曾经出现在聊天记录或公开场合，请到 OpenRouter 后台轮换，并同步更新仓库 Secret。

## 数据来源与许可

- OpenRouter Rankings: https://openrouter.ai/rankings
- OpenRouter Data API: https://openrouter.ai/docs/cookbook/administration/data-api
- 数据引用：**Source: OpenRouter (openrouter.ai/rankings), as of `<meta.as_of>`. Licensed under CC BY 4.0.**
- 本项目为独立可视化，与 OpenRouter 无隶属关系；榜单仅反映调用规模，不代表模型能力、质量或性价比。
