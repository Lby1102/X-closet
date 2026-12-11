# X Closet · 后端骨架（郭子骏）

后端公共基础：**共享契约 · 图片上传 · 任务框架 · 数据库 · 天气 · 多日规划**。
其他模块（识别/衣橱、推荐、试穿、反馈、路由）在这里实现任务处理函数即可接入。

> 状态：骨架 + 模块装配。17 个端点全部可调用；识别/衣橱/趋势/记忆（刘博远）、
> 推荐编排（唐睿彬）、复核端口（默认 SQL 版，可换徐宇飞）已经接进**同一套 SQL 数据源**，
> 其余端点仍是**契约占位实现（Mock）**，负责人替换时前端不用改。
> 装配与数据源位置见 [docs/统一数据源与装配入口.md](docs/统一数据源与装配入口.md)。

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
默认用 SQLite（`backend/runtime/xcloset.db`）+ 本地磁盘（`backend/uploads/`），零外部服务依赖。
用 PostgreSQL 时需安装 `vector` 扩展（Compose 的数据库镜像已包含），先执行
`python -m alembic upgrade head`。API 和 Worker 共享 `garment_vectors`；SQLite
仍用进程内向量。数据库中的向量只在同一用户、同一品类、同一模型下计算相似度。
默认的哈希向量只用于可复现联调，不代表真实图片语义相似度。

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
    db/            SQLAlchemy 表 + 读写函数（repositories，衣橱的唯一读写入口）
    guozijun/      我的四块：images / jobs / weather / planning（+ worker、router）
    integration/   SQL 端口 + 复核端口（把各模块的端口接到同一批表上）
    liuboyuan/     刘博远：识别 / 衣橱 / 趋势 / 记忆（已注入 SQL 存储）
    tangruibin/    唐睿彬：推荐编排 + 上下文压缩（register 后成为 recommendation handler）
    hezisen/       何梓森：偏好 / 反馈 / 意图路由（router 挂在 /api/v1）
    api/           剩余端点的契约占位（Mock）+ 刘博远模块桥接
    main.py        create_app()：唯一启动入口
  alembic/         数据库迁移（0001_initial_schema 建全部表）
  tests/           279 个用例（含刘博远/唐睿彬/何梓森的用例）
  docs/            对接说明（推荐模块 PR2、统一数据源与装配入口）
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

> 装配入口只有一处：`app/guozijun/bootstrap.py:build_services()`；数据源与端口位置见
> [docs/统一数据源与装配入口.md](docs/统一数据源与装配入口.md)。

### 8.1 刘博远（PR #1：识别 / 衣橱 / 趋势 / 记忆）

他的 PR 留了四个接入点，现在四个全部对上：

| 接入点 | 状态 |
|---|---|
| `app.shared` 同名模型 | ✅ 已对上；`Inspiration` / `Profile` 探测到他那边返回我的类 |
| `ImageStore`（`add/get/content`） | ✅ 注入 `ImageService`（SQL 元数据 + 本地磁盘） |
| `JobRunner` + `JobContext` | ✅ `garment_analysis` / `memory_update` / `inspiration_collection` 三个 handler 已接 |
| `GarmentRepository` / 偏好 / 画像 / 反馈 | ✅ 注入 SQL 端口（`app/integration/sql_storage.py`） |

他的业务代码没有改：`garments` 表是唯一衣橱，`/healthz` 的 `handlers` 会显示
`"garment_analysis": "liuboyuan"`。关掉桥接：`XCLOSET_LIUBOYUAN_BRIDGE=0`。

### 8.2 唐睿彬（PR #2：推荐编排 / 上下文压缩）—— 已收敛

他的业务逻辑（`RecommendationService.generate()` / `context.compress()`）不需要重写，
目录已迁到 `app/tangruibin/`，外壳交给骨架：

- 删除了第二个 FastAPI 应用（原 `app/main.py`）与 `InMemoryJobStore`；
- `app/tangruibin/schemas.py` 改为 `app.shared` 的别名层（字段只有一份）；
- `app/tangruibin/__init__.py:register(services)` 把推荐注册成 `recommendation` handler，
  四个端口（天气 / 衣橱 / 画像 / 趋势）全部来自 `Services`；
- 推荐结果由 `repositories.save_recommendation()` 落库，`GET /recommendations/{id}` 读同一组行。

原对接说明保留在 [docs/对接-推荐模块-PR2.md](docs/对接-推荐模块-PR2.md)。

### 8.3 徐宇飞（复核 + 前端）

复核端口有两套实现，接口一致（`check(user_id, draft, weather, profile)` + `calls`）：

| 实现 | 来源 | 何时生效 |
|---|---|---|
| `app/integration/review.py:SqlWardrobeReview` | 骨架内置 | 默认（PR #4 未合入时） |
| `app/integration/xuyufei_review.py:ExternalReview` | 徐宇飞 PR #4 的 `backend/xuyufei-review/` | `XCLOSET_REVIEW_BACKEND=auto` 时自动检测到就切 |

```powershell
XCLOSET_REVIEW_BACKEND=auto       # 默认：有 backend/xuyufei-review 就用徐宇飞的
XCLOSET_REVIEW_BACKEND=external   # 强制用徐宇飞实现（缺失直接报错，联调用）
XCLOSET_REVIEW_BACKEND=sql        # 强制用内置实现（docker-compose 里 api/worker 显式固定为 sql）
```

适配器负责三件事：按包加载那个带连字符的目录、注入「只返回当前用户已确认单品」的
loader（同一张 `garments` 表）、把结果转回共享模型并留 `calls`。`/healthz` 的
`assembly.review` 显示当前生效的是哪一个。

前端按 `/docs` 接，17 个端点全部可用；`/garments*` 已改走 `WardrobeService`（唯一写入口）。

### 8.4 何梓森（偏好 / 反馈 / 意图路由）—— 已接入

他的模块按骨架写的（直接 import `app.shared` / `repositories` / `Jobs`），原样搬进
`app/hezisen/`，`app/main.py` 挂载其 router；`contract_routes.py` 里重复的四个占位端点已删除。

| 端点 | 实现 | 数据落点 |
|---|---|---|
| `GET/PUT /preferences` | `app/hezisen/preferences.py` | `profiles.explicit` |
| `POST /feedback` | `app/hezisen/feedback.py` | `feedbacks` + 触发 `memory_update` Job（刘博远） |
| `POST /assistant/route` | `app/hezisen/routing.py` | 模型分类，无密钥时关键词回退 |

```powershell
XCLOSET_TEXT_API_KEY=sk-...                  # 留空 = 只走关键词
XCLOSET_TEXT_BASE_URL=https://api.deepseek.com/v1
XCLOSET_TEXT_MODEL=deepseek-chat
XCLOSET_ROUTE_KEYWORD_ONLY=true              # 强制关键词（演示/单测）
```

---

## 9. 测试

```powershell
cd backend
python -m unittest discover -s tests -q     # 279 个
python -m pytest -q                          # 等价
python scripts/acceptance_unified.py         # 统一数据源一键验收（14 项，带 request_id）
python scripts/verify_postgres.py --url postgresql+psycopg2://...   # PG：迁移+结构校验+验收
```

我的覆盖：共享契约字段与序列化、上传四类错误、幂等/超时/原子认领/超时清理/
投递补发、天气字段映射与缓存、多日规划的 7 种分支、17 个操作的 OpenAPI 完整性、
三个接入点（刘博远的共享模型+ImageStore+JobContext）、复核适配器（PR #4），
以及**统一数据源验收**（`tests/test_unified_data_source.py`：同一 `garment_id` 在
入库查询 / 推荐 / 复核三处一致，其他用户不可见，复核留调用记录，反馈写 `profiles` 行）。

---

## 10. 已知限制 / 下一步

1. 剩余 Mock 端点（试穿等）由各自负责人替换：任务类换 handler，同步类换 repository 调用；
2. 衣橱已在 SQL（`garments` 表）；**向量检索仍是进程内实现**，pgvector 就绪后替换
   `GarmentVectorStore` 即可，接口不动；
3. 模型密钥、对象存储（S3/OSS）尚未接入；
4. `Api.dispatch` 的整路由挂载没有做：现在用骨架的 17 个契约端点 + `WardrobeService`，
   避免两边同时改路由；需要他的独立 HTTP 入口时再挂；
5. 多日规划的复核端口默认仍是 `RuleReviewer`，接徐宇飞的 `review.check` 只差
   `bootstrap._assemble_modules` 里三行（等推荐链路的复核联调稳定再切）。
