# 衣物确认入库 · X Closet 前端

从一张照片开始：上传 → 等待识别 → 核对、修改标签 → **确认入库**。右侧列表及页面刷新都读同一用户的 `GET /api/v1/garments`，不会把尚未确认的识别结果当作衣橱数据。

## 本地启动

需要 Node.js 20.19+（20.x）或 22.12+，以及运行在本机的兼容后端。下面用 PowerShell 和[刘博远的 PR #1](https://github.com/Lby1102/X-closet/pull/1) 作为例子；**不需要合并 PR、模型账号或 GPU**。

**终端 A：启动后端 Mock。** 如果已经有 PR #1 的副本和 Python 环境，直接在它的 `backend/` 运行最后一行即可。否则，从团队仓库根目录另建一个只用于联调的工作目录：

```powershell
git fetch origin refs/pull/1/head:refs/remotes/origin/pr-1
git worktree add --detach ../X-closet-pr1-mock refs/remotes/origin/pr-1
cd ../X-closet-pr1-mock/backend
py -3.13 -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements-liuboyuan.txt
.\.venv\Scripts\python -B -m app.liuboyuan.http_server --port 8010 --users u_demo
```

**终端 B：在自己的开发仓库运行前端。**

```powershell
cd frontend
npm ci
npm run dev -- --port 5173 --strictPort
```

打开 `http://127.0.0.1:5173`，点 **用示例上衣**（随项目提供的合成 PNG），或自己选择/拖入一张不超过 10 MB 的 JPG 或 PNG。把颜色改为“雾蓝”，确认前右侧不应出现这件衣物；确认后刷新页面，应仍能看到“雾蓝”和同一个单品 ID。

![浏览器对接 PR #1 后的入库结果，衣物为合成示例](docs/wardrobe.png)

## 接口与协作边界

前端使用相对路径 `/api/v1`，默认 `X-User-Id: u_demo`。开发服务器将 `/api` 和 `/media` 同源代理至 `127.0.0.1:8010`；可参照 `.env.example` 在 `.env.local` 修改目标和演示用户。生产部署需由 Web 服务器配置同样的转发。只改 `frontend/`，未改动后端、共享模型或数据库。

| 操作 | 请求和前端行为 |
| --- | --- |
| 上传 | `POST /images`，用 `FormData` 提交 `file`，读取 `data.image_id` |
| 识别 | `POST /garments:analyze`，传 `{image_id}` 和 `Idempotency-Key`；提交响应丢失时重试复用同一键 |
| 查任务 | 每 2 秒 `GET /jobs/{job_id}`，只重查原任务；终态停止。失败显示错误及 `request_id`。放弃导入取消前端请求和轮询，不声称取消服务端任务 |
| 确认 | `POST /garments`，传 `{image_id,tags}`。只在用户确认后发送；确认响应不确定时，先按 `image_id` 回查，避免重复创建 |
| 回查 | `GET /garments`，读取 `data.items`。服务不可用时显示错误而非假装衣橱为空 |

PR #1 的 Mock（`5ea6fd8`）在内存中保留记录：**刷新页面不丢，重启 Mock 会清空**。此版本没有实现 `/media`，本次会话内最近 4 张入库照片可本地预览；刷新后若图片地址不可用则显示品类示意图，原标签仍从后端读取。不向浏览器持久化照片。本页不包含推荐复核、真实视觉识别或 OOTDiffusion 试穿。

## 验证

在 `frontend/` 运行：

```powershell
npm run format:check
npm run build
npx playwright install chromium
npm test
```

默认运行独立的浏览器契约测试（请求拦截）。如果已经安装 Chrome，可设置 `$env:PW_BROWSER_CHANNEL='chrome'`，不必另装 Chromium。想再跑上面的**真实 PR Mock 联调**，在同一个终端指定已有 `backend/` 和其 Python 后重跑：

```powershell
$env:X_CLOSET_MOCK_BACKEND = (Resolve-Path '../../X-closet-pr1-mock/backend').Path
$env:X_CLOSET_PYTHON = Join-Path $env:X_CLOSET_MOCK_BACKEND '.venv/Scripts/python.exe'
npm test
```

测试自行启动、停止隔离的服务（前端 `15173`，后端 `18010`），不会改动演示窗口的衣橱。真实联调用例不拦截 API 请求，使用合成上衣提交、修改标签、确认并刷新；桌面和手机尺寸的截图写入未跟踪的 `test-results/`。
