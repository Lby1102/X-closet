# 对接说明：唐睿彬推荐模块（PR #2）→ 后端骨架

> **状态：已落地**（分支 `feat/guozijun-unified-entry`）。代码已迁到 `backend/app/tangruibin/`，
> 由 `app/guozijun/bootstrap.py` 装配成 `recommendation` handler；本文保留为当时的对接依据，
> 最新的端口与启动方式见 [统一数据源与装配入口.md](统一数据源与装配入口.md)。

> 适用对象：唐睿彬、刘博远（审核）、徐宇飞（复核）。
> 结论先说：PR #2 的业务逻辑可以直接用，但**目录与契约需要收敛到骨架**，否则合并后
> 仓库里会有两个 FastAPI 应用、三套 `Job`，联调时不知道跑哪个。

## 1. 现在有什么

PR #2（`feat: align recommendation service interfaces`，13 个文件）自带了：

```
backend/tangruibin-recommendation/
  app/main.py         ← 第二个 FastAPI 应用（自带 /api/v1/recommendations、/api/v1/jobs、鉴权、中间件）
  app/schemas.py      ← 自己的一套 Job / JobError / Weather / Profile / Garment / Recommendation
  app/services.py     ← RecommendationService（推荐编排，价值所在）
  app/context.py      ← 上下文压缩（价值所在）
  app/adapters.py     ← 端口定义 + Demo 实现 + 适配器（价值所在）
  app/integrations.py ← 装配入口
```

`app/services.py` 里 `RecommendationService.generate()` 的编排逻辑、`context.py` 的压缩、
四参数复核契约都是实打实的工作量，**不需要重写**，只需要换掉外层的"壳"。

## 2. 与骨架重叠的部分

| PR #2 | 骨架里的对应物 | 处理建议 |
|---|---|---|
| `app/schemas.py` 的 `Job`/`JobError`/`JobStatus` | `app.shared.models.Job` | 删掉，改 `from app.shared import Job` |
| `app/schemas.py` 的 `Weather`/`Profile`/`Preferences`/`Garment`/`Tags`/`Candidate`/`Recommendation`/`Outfit` | `app.shared.models` 同名类 | 删掉，改 import |
| `app/schemas.py` 的 `RecommendationDraft`/`ReviewResult`/`ReviewIssue`/`ChatMessage` | **已补进** `app.shared.models` | 删掉，改 import |
| `app/main.py`（FastAPI app + 3 条路由 + 鉴权 + 中间件） | `app/main.py` + `app/api/contract_routes.py` | 删掉；推荐路由已经挂好，只需注册 handler |
| `InMemoryJobStore` | `app.guozijun.jobs.JobService` | 删掉；幂等/状态机/超时/重试都由框架负责 |
| 目录名 `tangruibin-recommendation/`（里面又有一个 `app` 包） | `backend/app/tangruibin/` | **必须迁**：两个 `app` 包会互相遮蔽 `import app` |

## 3. 迁移步骤

```powershell
cd backend
git mv tangruibin-recommendation/app app/tangruibin      # 1) 去掉第二个 app 包
# 2) 删除 app/tangruibin/schemas.py 与 app/tangruibin/main.py（已在 §2 说明）
# 3) 文件内 import 改指向共享契约与端口适配器
```

```python
# app/tangruibin/services.py 顶部
from app.shared import Job, Recommendation, RecommendationDraft, ReviewResult, Weather
from app.guozijun.ports import ReviewPortAdapter, StylistPortAdapter  # 需要时
```

```python
# app/tangruibin/__init__.py
from app.guozijun.bootstrap import Services

def register(services: Services) -> None:
    """把推荐编排注册成 recommendation 任务的处理函数。"""
    from app.tangruibin.integrations import build_recommendation_service

    recommendation_service = build_recommendation_service(
        weather=services.weather,
        wardrobe=WardrobeQueryAdapter(services),
        closet=ClosetSearchAdapter(services),
        memory=MemoryProfileAdapter(services),
        trends=TrendsAdapter(services),
    )

    async def handler(ctx):
        ctx.set_stage("generating")
        result = await recommendation_service.generate(ctx.user_id, payload_from(ctx))
        return result.model_dump(mode="json")

    services.jobs.register("recommendation", handler)
```

`app.guozijun.bootstrap` 里已经按"Mock 先占位、真实实现后覆盖"的方式注册了
`recommendation`，`register()` 会被自动调用（详见 `_try_bridge`），不需要改骨架代码。

## 4. 骨架这边已经准备好的东西

- **共享模型**（`app/shared/models.py`）：`Weather`（`fetched_at` 接收 `datetime` 也接收
  ISO 字符串，输出 ISO）、`Profile`、`Preferences`、`Candidate`、`Recommendation`、
  `Outfit`、`OutfitDraft`、`RecommendationDraft`、`ReviewIssue`、`ReviewResult`、
  `Trend`、`CompressedContext`、`ChatMessage` / `ConversationMessage`、`MessageRole`。
- **端口适配器**（`app/guozijun/ports.py`）：把 03 形状的
  `stylist.propose(user_id, input, context, review?)` 与
  `review.check(user_id, draft, weather, profile)` 翻译成多日规划内部用的单日端口，
  真实实现可以直接注入 `PlanningService(stylist=..., reviewer=...)`。
- **任务框架**：202 + Job、幂等键（输入摘要比对，冲突 409）、状态机、
  300 秒超时、失败写 `Job.error`、投递失败自动补发。
- **17 个端点**：`POST /api/v1/recommendations` 和 `GET /api/v1/recommendations/{id}`
  的契约已经挂好，现在的实现是 Mock，替换后前端零改动。

## 5. 还需要双方确认的两点

1. **`Job.request_id`**：PR #2 的 `Job` 多了一个 `request_id` 字段，02 的 Job 没有它
   （`request_id` 在响应包装层）。骨架里已按 02 只保留 7 个字段 —— 如果前端确实要用，
   建议读响应体的 `request_id`，不要塞进 Job。
2. **`messages` 默认值**：PR #2 用 `[]`，02 说"可选数组"。骨架保留 `None`（省略即
   `null`），传 `[]` 同样接受，不影响调用方。
