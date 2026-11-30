# X Closet · 后端骨架（郭子骏）

后端公共基础：**共享契约 · 图片上传 · 任务框架 · 数据库 · 天气 · 多日规划**。
其他模块（识别/衣橱、推荐、试穿、反馈、路由）在这里实现任务处理函数即可接入。

> 状态：骨架 PR。17 个端点全部可调用；非我负责的 14 个是**契约占位实现（Mock）**，
> 请求/响应结构与 02 完全一致，负责人替换实现时前端不用改。

---

## 1. 30 秒跑起来

```powershell
cd backend
py -m venv .venv
.venv\Scripts\activate
pip install -r requirements-dev.txt

python -m uvicorn app.main:app --reload --port 8000
```

打开 <http://127.0.0.1:8000/docs>，17 个端点都能直接调。
默认用 SQLite（`backend/runtime/xcloset.db`）+ 本地磁盘（`backend/uploads/`），零外部依赖。

想要一套现成数据：

```powershell
python scripts/seed_demo.py --user u_1 --weather hot
```

---

## 2. 目录结构

```
backend/
  app/
    shared/        02/03 的共享契约（Pydantic 唯一真源）
    core/          配置、数据库会话、鉴权、错误与响应包装、时间
    db/            SQLAlchemy 表 + 读写函数（repositories）
    guozijun/      我的四块：images / jobs / weather / planning（+ worker、router）
    api/           其余 14 个端点的契约占位（Mock）+ 刘博远模块桥接
    main.py        create_app()
  alembic/         数据库迁移（0001_initial_schema 建全部表）
  tests/           103 个用例（与刘博远的 112 个一起跑，共 215 个）
  scripts/         演示数据
  Dockerfile / requirements*.txt / pytest.ini / .env.example
docker-compose.yml  api + worker + postgres + redis
```

---

## 3. 共享契约（`app/shared`）

02 的九个结构 + 03 补的 `Profile` / `Candidate` / `Weather`，加上 17 个请求模型与
两种响应包装（`Envelope[T]` / `ErrorEnvelope`）。**全组只从这里取类型**，改字段改这里。

```python
from app.shared import Tags, Garment, Job, Envelope, PlanCreateRequest
```

三个等价入口：`app.shared.models`（真源）、`app.shared.contracts`、`app.shared.schemas`。
刘博远的模块按这三个名字依次探测，命中后自动切换到共享类型 —— 他那边零改动。

序列化规则（02）：可选标量省略 → `null`；数组省略 → `[]`；成功时 `result` 有值且
`error=null`，失败相反；查询失败的 Job 仍返回 **200**。

---

## 4. 任务框架

### 4.1 写一个处理函数

```python
from app.guozijun.jobs import JobContext, JobFailure

async def garment_analysis(ctx: JobContext) -> dict:
    ctx.set_stage("calling_vision_api")       # 前端轮询可见
    ctx.add_warning("趋势查询失败，已跳过")     # 写进 Job.warnings
    image_id = ctx.param("image_id")
    ...
    return {"image_id": image_id, "tags": tags}  # 直接成为 Job.result
```

失败就抛业务错误（带 `code / message / retryable`）：

```python
raise JobFailure("UPSTREAM_FAILED", "视觉模型超时", retryable=True)
```

本项目的 `ApiError` 家族、刘博远的 `ModuleError` / `TrendError` / `MemoryError`
都被识别（按属性取值），不需要 import 我的类。

### 4.2 注册

```python
services.jobs.register("garment_analysis", my_handler)   # 覆盖 Mock，会打日志
```

### 4.3 三种执行后端（`XCLOSET_JOB_BACKEND`）

| 值 | 行为 | 用途 |
|---|---|---|
| `inline` | 提交后在 Web 进程里异步跑 | 单测、单机演示 |
| `polling` | 独立的 Worker 轮询数据库认领（默认） | 没 Redis 也能看到 `queued → running` |
| `celery` | Celery + Redis 队列 | 03 的目标形态，生产 |

```powershell
python -m app.guozijun.worker --loop     # polling Worker 常驻
python -m app.guozijun.worker --once     # 跑完当前队列就退出
python -m app.guozijun.worker --sweep    # 清理 running 超时任务

# Celery（Windows 必须 --pool=solo）
celery -A app.guozijun.worker.celery_app worker --pool=solo -Q xcloset -l info
```

### 4.4 框架保证的语义

- 创建任务 + 幂等键 + 输入在**一个事务**里提交，提交后投递；
- 同一用户 + 同一路径 + 同一键 + 同一输入 → **复用原任务**；输入不同 → **409**；
- Worker 用 `UPDATE ... WHERE status='queued'` **原子认领**，重复投递不会跑两次；
- 结果与 `succeeded` 状态**一起提交**；
- 执行超时 **300 秒** → `TASK_TIMEOUT`；`running` 超时由 `sweep_stale()` 转 `failed`；
- 外部生成可存 `provider_task_id` 复用查询，防重复生成。

---

## 5. 数据库

- 开发：SQLite，`create_all()` 自动建表，零配置；
- 生产：PostgreSQL，`alembic upgrade head`；
- 表结构由我统一维护（01 文档：数据库结构变更统一由郭子骏合入），各模块写自己的
  repository；`app/db/repositories.py` 是参考实现。

```powershell
$env:XCLOSET_DATABASE_URL = "postgresql+psycopg2://xcloset:xcloset@localhost:5432/xcloset"
alembic upgrade head          # 建表
alembic check                 # 校验 models 与库是否一致
alembic revision --autogenerate -m "add xxx"
```

11 张表：`users / images / garments / inspirations / outfits / recommendations /
feedbacks / profiles / jobs / idempotency_keys / plans`。

---

## 6. 天气

`weather.get(city, date)` → `apparent_temp_c`、`rain_probability`(0–100)、
`wind_kph`、`fetched_at`（ISO 8601）。Open Meteo + 城市地理编码，Redis 缓存 30 分钟
（无 Redis 自动降级为进程内缓存）。

```powershell
$env:XCLOSET_WEATHER_FIXTURES = "hot"    # 04 验收：晴热
$env:XCLOSET_WEATHER_FIXTURES = "rain"   # 04 验收：降温有雨
$env:XCLOSET_WEATHER_FIXTURES = "off"    # 模拟故障 -> WEATHER_UNAVAILABLE
```

失败按 03 的约定**终止本任务**，不是警告。

---

## 7. 多日规划

`POST /api/v1/plans`（202 + Job，`type=plan`），result 为
`{plan_id, days:[{date, outfit}], packing_garment_ids}`。

流程：逐日天气**并行**查 → 逐日生成搭配 → 按 `garment_id` 跨日去重计数 →
超过 `max_items` **最多调整一次** → 逐日复核（失败修订一次）→ 保存 Plan 与 Outfit。

依赖是三个端口，联调时换成真实实现即可：

| 端口 | 真实来源 |
|---|---|
| `WardrobePort` | 刘博远的衣橱查询 |
| `StylistPort` | 唐睿彬的 `stylist.propose` |
| `ReviewPort` | 徐宇飞的 `review.check` |

无解时返回 `PLAN_CONSTRAINT_UNSATISFIED`；衣橱为空 `WARDROBE_EMPTY`。

---

## 8. 与其他模块的对接

### 8.1 刘博远（PR #1：识别 / 衣橱 / 趋势 / 记忆）

他的 PR 留了四个接入点，我这边对上三个：

| 接入点 | 状态 |
|---|---|
| `app.shared` 同名模型 | ✅ 已对上；`Inspiration` / `Profile` 探测到他那边返回我的类 |
| `ImageStore`（`add/get/content`） | ✅ `ImageService` 签名一致，可直接传给他的 `build_services(image_store=...)` |
| `JobRunner` + `JobContext` | ✅ `submit/register/get` 一致；`ctx.set_stage/add_warning/param` 一致 |
| `Api.dispatch` 挂 FastAPI | ⏳ 待他 PR 合并后按 `api.py` 的方法逐个挂（`app/api/legacy_bridge.py` 已留位置） |

`garment_analysis` 已自动切到**他的真实识别实现**（`/healthz` 的 `handlers` 字段可见
`"garment_analysis": "liuboyuan"`）。关掉桥接：`XCLOSET_LIUBOYUAN_BRIDGE=0`。

### 8.2 唐睿彬（PR #2：推荐编排 / 上下文压缩）

他没有骨架可依，自己复制了一套 `Job` / `Weather` / `Profile`，还建了第二个 FastAPI 应用。
收敛方案写在 [docs/对接-推荐模块-PR2.md](docs/对接-推荐模块-PR2.md)，要点：

- **共享模型已补齐**他要的 `RecommendationDraft` / `ReviewResult` / `ReviewIssue` /
  `Trend` / `CompressedContext` / `ChatMessage`，他删掉 `schemas.py` 改 import 即可；
- **端口适配器** [app/guozijun/ports.py](app/guozijun/ports.py) 把 03 形状的
  `stylist.propose(user_id, input, context, review?)` 与
  `review.check(user_id, draft, weather, profile)` 翻成多日规划内部端口；
- 他的 `RecommendationService.generate()` / `context.py` 是真实工作量，**不需要重写**，
  只需删掉 `main.py` 与 `InMemoryJobStore`，改成注册一个 `recommendation` handler；
- `Weather.fetched_at` 已改成同时接受 `datetime` 与 ISO 字符串（他的模型用 datetime，
  02 要求输出 ISO），两边都不用改。

### 8.3 徐宇飞（复核 + 前端）

`review.check` 用 §8.2 的 `ReviewPortAdapter` 直接接；前端按 `/docs` 接，
17 个端点全部可用。

---

## 9. 测试

```powershell
cd backend
python -m unittest discover -s tests -q     # 239 个（其中 112 个是刘博远的）
python -m pytest -q                          # 等价
```

我的 127 个覆盖：共享契约字段与序列化、上传四类错误、幂等/超时/原子认领/超时清理/
投递补发、天气字段映射与缓存、多日规划的 7 种分支、17 个操作的 OpenAPI 完整性、
三个接入点（刘博远的共享模型+ImageStore+JobContext）、以及把 03 形状的
生成/复核函数接进规划模块的端口适配器。

---

## 10. 已知限制 / 下一步

1. 14 个 Mock 端点要由各自负责人替换（任务类换 handler，同步类换 repository 调用）；
2. 刘博远模块目前是内存存储，换成 PostgreSQL 后规划才能读到他入库的单品；
3. 模型密钥、对象存储（S3/OSS）、pgvector 尚未接入；
4. `Api.dispatch` 的整路由挂载等他 PR 合并后再做，避免两边同时改路由。
