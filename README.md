# jlpt-news-data

`jlpt.toolyoyo.com` 每日日语新闻（阅读、视频与听力）自动化数据生产仓库。

## 1. GitHub Secrets 配置

在仓库 **Settings -> Secrets and variables -> Actions** 中配置：

- `LLM_API_KEY`
- `LLM_BASE_URL`（如 `https://api.deepseek.com` 或 `https://generativelanguage.googleapis.com/v1beta/openai/`）
- `LLM_MODEL`（如 `deepseek-chat`、`gemini-2.5-flash`）
- `AZURE_SPEECH_KEY`
- `AZURE_SPEECH_REGION`（推荐 `japaneast`）
- `YT_CLIENT_ID`
- `YT_CLIENT_SECRET`
- `YT_REFRESH_TOKEN`（本地运行 `python scripts/get_youtube_token.py` 授权获取）
- `BILI_COOKIES`（本地 `biliup login` 生成的 `cookies.json` 全文）

## 2. 自动调度

- 每日 UTC 22:30（北京时间次日 06:30 / 东京时间 07:30）自动执行 `.github/workflows/daily-jlpt-news.yml`。
- 可随时在 GitHub Actions 页面手动触发 **Run workflow** 测试首条新闻生产与上传。

## 3. IndexNow 自动推送

- 站点根目录校验文件：`https://jlpt.toolyoyo.com/88fef51472a3957ca61e517074b66544.txt`（内容为 Key 本身）。
- 每日新闻工作流在 **第 8 步成功提交并推送数据后**，执行 `scripts/indexnow_push.py` 向 `https://api.indexnow.org/indexnow` 提交本次新闻 URL：8 个语种的 `/news` 入口与 `/news/{date}` 详情页（共 16 条，统一使用规范语言前缀，不含 `?lang=`）。
- 脚本会先确认 Key 文件可访问并等待所有 URL 返回 HTTP 200（最长 360 秒），无新增/变更时跳过；网络或接口失败仅输出 `::warning::`，不会中断主发布流程。
- 本地预演：`python3 scripts/indexnow_push.py --date YYYY-MM-DD --dry-run`。
