# 推荐数据接口交接与 PostgreSQL 验收

基线：`main@8fd44a8`（PR #10 合入后）。本交接仅增加说明和示例，**没有接口字段、业务行为或数据库结构变更**。推荐侧可继续复用现有装配，不必新建 API、表或服务实例。

## PostgreSQL：启动和验收

API 和独立 Worker 使用同一个 `XCLOSET_DATABASE_URL` 和可共享的 `XCLOSET_MEDIA_ROOT`。本地测试用 `pgvector/pgvector:pg16`，PostgreSQL `16.16`，`vector` 扩展 `1.0.0`。数据库需支持 `vector`，且迁移账号可安装扩展，或由管理员预先安装。

在隔离测试库上，从 `backend/` 执行（连接串通过环境变量传入，不把凭据写入仓库或日志）：

```bash
export XCLOSET_REVIEW_BACKEND=external XCLOSET_JOB_BACKEND=inline
python scripts/verify_postgres.py --user u_handoff_check --other u_handoff_other
XCLOSET_TEST_POSTGRES_URL="$XCLOSET_DATABASE_URL" python scripts/verify_postgres.py --data-handoff
XCLOSET_TEST_POSTGRES_URL="$XCLOSET_DATABASE_URL" \
  XCLOSET_DATABASE_URL=sqlite:///:memory: XCLOSET_JOB_BACKEND=inline \
  XCLOSET_REVIEW_BACKEND=sql XCLOSET_REVIEW_SCENARIO_STYLIST=false \
  python -X utf8 -m pytest -q -rs
```

`verify_postgres.py` 会对目标库执行 `python -m alembic upgrade head`、`python -m alembic check`，再跑联合验收。专项用例需要测试账号能创建独立临时数据库，不使用生产库。全量命令有部分用例使用临时 SQLite；设置 `XCLOSET_TEST_POSTGRES_URL` 后另有真 PostgreSQL 用例参与。

| 范围 | 2026-12-12 对上述基线的实测 |
| --- | --- |
| 空库迁移 | `0001`（业务表）→ `0002`（衣橱向量）→ `0003`（趋势案例）；`alembic check` 通过，无待生成迁移。 |
| 同库与用户隔离 | 联合验收 14/14：确认前不进衣橱，确认后查询、推荐、`ExternalReview` 使用同一份 SQL 衣橱；另一用户查询不到、复核拒绝。 |
| 偏好、反馈、记忆 | PostgreSQL 专项 4/4：偏好经重建应用仍可读取；同一用户重复反馈得到原 ID 和原记忆 Job；失败时反馈、Job、幂等记录一起回滚；成功记忆 Job 返回版本 `1`，画像版本、标签权重和显式禁忌可回查；跨用户 Job 返回 404；两个连接竞争写入只允许一个版本更新成功。 |
| 向量、趋势 | 真 PostgreSQL 用例验证两个独立连接共享向量、品类变更和用户/模型隔离；趋势案例跨实例持久化、来源与图片组合去重、按场景季节查询；喜好图另有去重和回查验证。 |
| 全量回归 | `355 passed, 1 skipped`。跳过的是验证外部复核器缺失时的行为，本版已包含该模块。 |

上述 14 项使用进程内任务，不是本轮重新验收独立 Worker。独立 API/Worker 的固定三场景可参见[已合入的联合回执](复核接入联合验收回执-2026-12-11.md)。

## 睿彬接入：直接复用 Services

已有装配：[推荐依赖](../app/tangruibin/integrations.py)、[推荐适配器](../app/tangruibin/adapters.py)、[共享模型](../app/shared/models.py)。下面是内部异步调用，样例中的 ID、图片和响应为合成数据；不是 HTTP 路由，也不包 `data` 或 `request_id`。

### 衣橱与参考图候选

- `await services.wardrobe.list(user_id)` → 本人已确认的 `Garment[]`（`garment_id`、`image_id`、`image_url`、`tags`）。无已确认衣物返回 `[]`；推荐层报 `WARDROBE_EMPTY`。
- `await services.closet.search(user_id, image_id, limit=10)` → `Candidate[]`，每品类取前 `limit` 件，限制在 `1–50`。同一品类分数降序、同分按 ID；推荐侧再与天气/禁忌筛选结果取交集。参考图必须已上传且归本人所有。

```json
[{"garment_id":"gar_example","image_url":"/media/u_example/img_example.png","score":1.0}]
```

失败样例（异常字段，不是返回字典）：`{ "code": "IMAGE_NOT_FOUND", "status_code": 404 }`（参考图不存在或不归本人）；向量上游故障抛 `UPSTREAM_FAILED`，可重试。HTTP 提交推荐时会先校验参考图归属，找不到直接返回 404、不创建任务。若已创建任务后发生检索错误，推荐层加 `REFERENCE_SEARCH_UNAVAILABLE` warning，再使用其他合规衣物。未生成向量的部分衣物可由 `closet.search_with_warnings(...)` 返回 `(items, warnings)`；当前推荐适配器调用 `search(...)`，**不会透传这类部分缺失提示**。

### 画像与反馈

`await services.memory.get(user_id)` → `Profile`。新用户无反馈时版本为 `0`；显式禁忌优先，喜好图最多最近 3 张。反馈提交后，以返回的 `memory_job_id` 轮询 `GET /api/v1/jobs/{job_id}`，待 `succeeded` 再按新画像结果验收。该调用不接受前端自报的其他用户 ID，调用方使用统一鉴权得出的用户。

```json
{
  "explicit":{"liked_styles":["minimal"],"avoid_tags":["red"]},
  "learned_weights":{"minimal":1.0,"red":0.0},
  "inspiration_image_urls":[],
  "version":1
}
```

失败样例：SQL 画像/偏好读取抛异常时，推荐 Job 失败并返回 `error.code=UPSTREAM_FAILED`、`error.retryable=true`，不保存推荐。只有喜好图片读取失败时允许返回空图列表。HTTP 反馈成功 `201` 的包装示例：

```json
{"data":{"feedback_id":"fb_example","memory_job_id":"job_memory_example"},"request_id":"req_example"}
```

### 趋势案例

`await services.trends.search(scene, season, limit=3, user_id=user_id)` → `TrendCase[]`。推荐统一使用 `await services.trends.search_with_warnings(scene, season, limit=3, user_id=user_id)` → `(items, warnings)`，必须传当前用户，不依赖演示用户默认值。适配后的 `Trend` 保留 `summary`、`image_url`、`source_url`、`tags`；原始案例的 `case_id`、`style`、`scene`、`season` 不传给推荐模型。当前无匹配返回 `([], [])`；失败示例为 `([], ["TREND_SEARCH_FAILED: …"])`，推荐继续并保留警告（不要把内部异常明细作为面向用户的提示）。

```json
[{
  "summary":"纯色轻薄通勤搭配",
  "image_url":"https://example.invalid/look.png",
  "source_url":"https://example.invalid/trends",
  "tags":["minimal"]
}]
```

## 剩余配置和边界

- **衣橱向量：** PostgreSQL 已接 `PgGarmentVectorStore`，列宽 `512`，按用户、品类、模型隔离；SQLite 才是进程内存向量。当前服装图和参考图都用 `HashImageEmbedder`，不是语义模型，没有可直接开启的真实 Embedding 配置。待确定图像 Embedding 供应方、HTTPS 端点、模型、凭据和输出维度，统一让 API/Worker 使用同模型；换维度需新迁移、换模型需重建索引，不能混用旧哈希向量。
- **趋势：** `trend_cases` 已持久化；按场景、季节及新旧程度查询，不是文本语义 RAG。真实采集需在进程环境配置经授权的 `TREND_SOURCES` 地址；未配置时返回 `TREND_SOURCES_MISSING`。当前抽取为规则示例。完整语义检索还缺文本 Embedding 供应方/模型/凭据/维度、案例向量列与历史回填；这轮未抓取线上内容。
- **衣物识别与图片：** `XCLOSET_VISION_API_KEY`、`XCLOSET_VISION_BASE_URL`、`XCLOSET_VISION_MODEL` 用于实际视觉识别，不等同于图像 Embedding。本次无外部模型调用。联合验收覆盖合成上传和确认入库；图片当前由 `LocalDiskStorage` 写入共享媒体目录，`/media` 静态提供，非对象存储。浏览器访问、对象存储与访问控制、真实试穿/成图质检由宇飞另行验收，不能用现有 Mock 试穿成功代替。

下一步：由推荐侧在独立 API/Worker 的同库配置下接续真实推荐，核对候选、画像版本和趋势降级，再复跑通过保存、修订一次后保存、两次拒绝不落库。不需要为这份说明另做迁移；待联调复测后再合入本交接 PR。
