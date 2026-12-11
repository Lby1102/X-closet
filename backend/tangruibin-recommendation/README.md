# X-Closet 多模态推荐模块

这是唐睿彬负责模块的独立验收入口，包含推荐编排、Job API、可独立启动的轮询 Worker、天气、多日规划和意图路由。固定验收输入使用本地样例，服务接口可在 `/docs` 和 `/openapi.json` 查看。

## 启动

需要 Python 3.10 或更新版本，建议安装 Python 3.12。安装包可从 [Python 官方 Windows 下载页](https://www.python.org/downloads/windows/)获取。安装后关闭并重新打开 PowerShell，确认 `py --version` 能显示版本号。

先在 PowerShell 切换到本 README 所在的项目目录。首次运行时复制本地环境配置：

```powershell
Copy-Item .env.example .env
notepad .env
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt
uvicorn app.main:app --reload --port 8000
```

再开一个 PowerShell 窗口，进入同一目录并启动独立 Worker：

```powershell
.\.venv\Scripts\python.exe -m app.worker
```

API 和 Worker 通过同一个 `runtime/tasks.sqlite3` 队列文件交接任务。验收固定输入时 `.env.example` 默认设 `XCLOSET_WEATHER_FIXTURES=warm`；真实天气运行时清空该值并使用 Open-Meteo。Worker 日志会显示认领的 `job_id`、任务结果和本次复核调用次数。

若 PowerShell 阻止激活虚拟环境，可跳过激活，改用：

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m uvicorn app.main:app --reload
```


服务启动时会读取本文件夹的 `.env`。默认允许 `demo-user` 和三分支固定验收用户 `u_fx_review`。推荐和规划请求必须带 `Idempotency-Key`；相同输入复用原 Job，不同输入返回 409。生产环境应将 SQLite `JobStore` 替换为刘博远本地验证的 PostgreSQL Job 存储，并接入统一认证。

### 与共享服务接口对接

推荐流程保留了共享服务的接口适配层，不包含组员 Mock 的实现或演示数据。对接关系如下：

| 推荐模块端口 | 共享服务接口 |
| --- | --- |
| `WardrobePort.list_confirmed(user_id)` | `wardrobe.list(user_id)` |
| `WardrobePort.search(user_id, image_id, limit)` | `closet.search(user_id, image_id, limit)` |
| `ProfilePort.get(user_id)` | `memory.get(user_id)` |
| `TrendPort.search_with_warnings(...)` | `trends.search_with_warnings(..., user_id=user_id)` |

`app/integrations.py` 提供组合入口；应用接入时把共享服务实例传入即可。用户 ID 会由推荐流程透传给衣橱、图片检索、画像和趋势接口。当前独立运行仍使用项目自带的 `Demo*` 服务。

### 推荐处理器接口

`app.processor.recommendation_processor(service)` 返回共享任务框架可注册的处理函数。调用签名与 Job 框架约定一致：

```python
async def handler(ctx: JobContext) -> dict:
    ...

services.jobs.register("recommendation", recommendation_processor(service))
```

`JobContext` 使用共享框架字段：`user_id`、`params`、`param()`、`set_stage()`、`add_warning()`。处理器只返回 `dict`；推荐结果、天气快照及规划结果由 Worker 在任务成功时一并保存。当前目录的独立 API 以同一处理器契约接 SQLite 队列；接入刘的 PostgreSQL JobService 时复用处理器，不沿用这份本地队列存储。

默认演示账号为 `demo-user`。固定复核账号 `u_fx_review` 使用文档中的三件合成衣物。Job 和已通过的推荐写入 SQLite，API 或 Worker 重启后仍可查询；只有复核通过才会写推荐记录。Worker 与 API 必须使用同一目录和相同 `XCLOSET_TASK_DB`。

## 一次推荐请求

```http
POST /api/v1/recommendations
X-User-Id: demo-user
Idempotency-Key: demo-rec-001
Content-Type: application/json
```

```json
{
  "city": "上海",
  "date": "2026-11-25",
  "scene": "commute",
  "request": "简约一点，舒服，别推荐红色",
  "reference_image_id": "img_reference_01",
  "messages": [
    {"role": "user", "text": "我平时喜欢简约通勤风。"},
    {"role": "assistant", "text": "收到。"},
    {"role": "user", "text": "今天通勤，别推荐红色。"}
  ]
}
```

创建请求返回 HTTP 202 和 Job。客户端继续每两秒查询 `GET /api/v1/jobs/{job_id}`，直到 `succeeded` 或 `failed`。成功 Job 的 `result` 包含 `recommendation_id`、搭配和警告；天气快照与推荐在成功事务中一并保存。然后可用 `GET /api/v1/recommendations/{recommendation_id}` 读取已保存结果。重复提交相同用户、路径、幂等键和请求体会复用 Job；同键不同请求体返回 409。

成功结果结构示意：

```json
{
  "data": {
    "job_id": "job_<id>",
    "type": "recommendation",
    "status": "succeeded",
    "stage": "completed",
    "result": {
      "recommendation_id": "rec_<id>",
      "outfits": [
        {"outfit_id": "outfit_<id>", "garment_ids": ["g_top_white", "g_bottom_black"], "reason": "简约通勤组合，适合当前天气。"}
      ],
      "warnings": []
    },
    "error": null,
    "warnings": []
  },
  "request_id": "req_<id>"
}
```

失败仍通过 Job 查询：天气依赖失败时 `status=failed`、`result=null`、`error.code=WEATHER_UNAVAILABLE`；衣橱为空为 `WARDROBE_EMPTY`；没有合格搭配或复核两次未通过为 `NO_VALID_OUTFIT`。趋势不可用时任务继续并带 `TREND_UNAVAILABLE` 警告。参考图检索不可用也会带警告并回退到合规衣橱候选。

### 三种固定复核联调结果

在 API 与 Worker 都启动后运行：

```powershell
py -3.12 scripts/acceptance_worker.py
```

脚本按顺序提交三条固定请求、轮询 Job 直到结束，并检查 SQLite 中已保存的推荐数：

| 请求文字 | 复核路径 | 期望保存数 |
| --- | --- | ---: |
| `FIXTURE:PASS` | 首次复核通过 | 1 |
| `FIXTURE:REVISE` | 首次草案含无效鞋，按 issue 修订成 `g_fx_shoes` 后通过 | 1 |
| `FIXTURE:FAIL` | 两轮草案都含无效鞋，Job 返回 `NO_VALID_OUTFIT` | 0 |

脚本输出提交与轮询的 `request_id`、`job_id`、最终状态及保存数。Worker 控制台记录每个 Job 的复核次数。

### 多日规划与意图路由

`POST /api/v1/plans` 创建 `type=plan` Job；Worker 并行读取各日天气，逐日调用推荐与复核，并在 `max_items` 内选择跨日搭配。结果可由 `GET /api/v1/plans/{plan_id}` 查询。

`POST /api/v1/assistant/route` 是同步接口。配置 `XCLOSET_TEXT_API_KEY` 后使用 OpenAI 兼容文本接口抽取意图和参数；未配置密钥或模型调用失败时用关键词规则回退。

天气固定模式：`warm`（26℃晴）、`hot`（32℃晴）、`rain`（9℃有雨）、`fail`（模拟天气错误）。留空时调用 Open-Meteo，并缓存 30 分钟。

## 代码分层

- `app/schemas.py`：共享请求、响应、Job、衣物、天气、画像、草案和复核 Pydantic 类型，限制场景、消息角色和必填字段。
- `app/context.py`：`compress(messages)` 将最近文本整理成 `scene`、`preferences`、`constraints`、`summary`。禁忌语句单独保留；图像、天气数值和单品 ID 在独立字段里传递，不被摘要替代。
- `app/adapters.py`：天气、衣橱、画像、趋势、生成和复核的接口边界，以及本地演示适配器。复核接口按 v1 使用 `review.check(user_id, draft, weather, profile)` 四个参数；本地演示复核器会按用户 ID 检查草案中的衣物是否在已确认衣橱中。趋势检索带 `user_id`，并通过 `search_with_warnings` 统一返回案例和警告。组员服务就绪后替换这些端口。
- `app/services.py`：推荐主流程。并行读取天气、已确认衣橱、画像、趋势和压缩上下文；天气与其他必要依赖失败时停止，趋势失败时警告后继续。接着按禁忌和简单天气规则过滤，参考图检索结果与过滤结果取交集，交集较少时从合规衣物补齐。生成草案后调用复核，最多修订一次，通过后保存推荐。
- `app/main.py`：HTTP API、用户头校验、请求 ID、幂等键、异步 Job 状态流转，以及推荐和任务查询。

## 适配和当前边界

此 `1240ec0` 基线没有刘博远尚未合入的统一 PostgreSQL 后端。因此当前独立验收目录用 SQLite `JobStore` 验证 API 与 Worker 的跨进程队列、幂等、认领和成功原子保存；固定输入使用演示衣橱、画像及确定性生成器。拿到刘本地已验证的统一后端后，应把 `JobStore` 换成统一 Job/PostgreSQL 服务，并把演示衣橱、画像和本地复核替换为共享服务与徐宇飞的复核实现。默认 `RuleBasedStylist` 只验证编排流程，不是视觉语言模型。天气过滤温度阈值是演示策略；图片地址在上下文中以 ID/URL 字段传递，接入多模态模型时仍需真实图片存储与模型适配器。

本实现对外路径遵循 `/api/v1` 契约。缺少/未知用户为 401，幂等冲突为 409，请求字段无效为 422。天气、衣橱和搭配等后台执行错误写入 Job.error；查询 Job 本身仍返回 200。API Key 不放入代码，应通过本地 `.env` 或部署密钥配置注入。
