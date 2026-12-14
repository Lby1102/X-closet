# X Closet 本机交付

本目录提供 Windows Git Bash 和 PowerShell 的本机启动入口。脚本只监听 `127.0.0.1`，默认启动 API、独立 polling Worker 和 Vite 前端；不启动 Redis。API 和 Worker 读取同一数据库及同一媒体目录。

## 入口

在项目根目录执行：

```powershell
powershell -ExecutionPolicy Bypass -File scripts/local.ps1 start
powershell -ExecutionPolicy Bypass -File scripts/local.ps1 status
powershell -ExecutionPolicy Bypass -File scripts/local.ps1 stop
```

Git Bash 可以调用：

```bash
powershell.exe -NoProfile -ExecutionPolicy Bypass -File scripts/local.ps1 start --demo --weather hot
```

默认端口是 API `8040`、前端 `5179`、Docker pgvector `55439`。端口被占用时请传 `--api-port`、`--frontend-port` 或 `--db-port`。默认前端模式是 Vite dev；项目维护者已经执行 `npm ci` 和 `npm run build` 时，也可以使用 `--frontend-mode preview`。

## 演示模式

`start` 默认等价于离线演示：规则推荐、关键词路由、SQL 复核、Mock 试穿、`hash` 向量和天气 `hot` fixture。天气可独立选择：

```powershell
scripts/local.ps1 start --demo --weather hot
scripts/local.ps1 start --demo --weather rain
scripts/local.ps1 start --demo --weather off
```

`/healthz` 会返回 `weather_fixtures`，演示时应显示 `hot`、`rain` 或 `off`；真实天气则显示 `live`。演示配置中的 Mock/规则属于明确的演示实现，不代表外部服务已接通。

## 数据库和运行时文件

默认优先使用 Docker 镜像 `pgvector/pgvector:pg16`，容器名为 `xcloset-delivery-db`，数据卷为 `xcloset-delivery-db-data`。首次启动生成随机数据库密码并写入：

```text
backend/runtime/local-delivery/postgres.env
```

该目录已被现有 `backend/runtime/` 忽略。密码不会进入命令行参数、状态输出或日志。`stop` 只停止专用容器，保留数据卷；不会删除数据库数据。

已有 PostgreSQL 时跳过 Docker，并在 `backend/.env` 或当前环境提供数据库 URL：

```powershell
scripts/local.ps1 start --skip-docker --demo
```

需要显式存在 `XCLOSET_DATABASE_URL`。启动前自动执行 `alembic upgrade head`。

媒体默认写入 `backend/runtime/local-delivery/uploads`，API 和 Worker 共用该目录。

## 真实模式

真实模式不填假接口，也不会把规则或 Mock 静默当成真实服务：

```powershell
scripts/local.ps1 start --real --clip --weather hot
```

2026-12-13 按项目所有者指定的自有中转站模型接入。文本和视觉使用 `gpt-6.2-sol`，图像编辑使用 `gpt-image-2`。对应模型名保存在本机私有配置中。上述命令使用固定高温天气，`--weather live` 使用实时天气。

脚本读取 `backend/.env`；若存在本机私有中转配置，也读取 `backend/runtime/delivery-private/relay.env`。共享配置模板 [backend/.env.relay.example](../backend/.env.relay.example) 已保存中转站基址、模型名及超时，API key 使用 `YOUR_BOYUAN_RELAY_API_KEY` 占位符。复制为 `backend/.env` 并填入获授权的 key 后即可使用。`.env`、`*.env` 和 `backend/runtime/` 由 `.gitignore` 排除。

真实模式要求文本和视觉网关配置完整，并强制真实推荐、上下文、趋势抽取和视觉复核。试穿 provider 支持以下配置。

- `XCLOSET_TRYON_PROVIDER=relay` 且配置 `XCLOSET_IMAGE_EDIT_MODEL`：使用已接入的图像编辑中转站。
- `XCLOSET_TRYON_PROVIDER=fashn`：还必须配置 `XCLOSET_TRYON_API_KEY`。
- 若不想启用真实试穿，必须显式设置 `XCLOSET_TRYON_PROVIDER=mock`，启动输出会显示 Mock，不会假装真实。

真实模式默认任务超时 `900` 秒，允许覆盖 `XCLOSET_JOB_TIMEOUT_SECONDS`，以容纳最多两次约 240 秒的图像编辑/质量检查流程。真实外部 API 的可用模型、额度和网络连通性仍需用户自己的配置和授权验证；脚本不注册外部服务、不购买服务、不自动下载模型。

## Python 和 CLIP

脚本会依次发现项目外 `.zcode/xcloset-venv`、项目外 `.zcode/clip-venv`、项目内环境和当前 Python，也可以显式指定：

```powershell
scripts/local.ps1 start --python C:\path\to\python.exe --demo
```

`--clip` 只使用本机已经安装且缓存的固定 CLIP 模型，不自动长下载。缺依赖或缓存会在启动前失败。模型安装与缓存约束见 `backend/docs/local-clip.md`。

## 进程安全和日志

状态、run id、启动命令和工作目录写入 `backend/runtime/local-delivery/state.json`；服务日志为 `api.log`、`worker.log`、`frontend.log`，迁移日志为 `migration.log`。每个服务在独立 Windows Job 中启动。`stop` 会验证 run id、Job 成员关系、PID、精确启动命令和工作目录，身份不匹配时拒绝结束该进程，避免 PID 重用误杀其他程序。

健康检查失败会只回收本次 run 的已验证进程及本次启动的数据库容器；已有数据库或其他容器不会被删除。状态文件无法完成身份验证时保留现场，需先检查日志和 `status` 输出。

## 演示顺序

1. 打开本机前端，查看底部健康信息中的向量模型和试穿模式。
2. 在衣橱上传单件服装，等待识别，人工核对标签后确认入库，再刷新检查。
3. 在偏好页保存喜欢风格、禁忌标签和喜好图片，创建并查看灵感收藏。
4. 在推荐页填写城市、日期和场景，可附参考图片，提交后查看搭配、理由、天气及 warning。
5. 对已保存搭配提交喜欢或点踩，等待记忆任务成功后再次推荐。
6. 在多日规划页填写日期和场景，设置行李上限，检查每日搭配及合并打包清单。
7. 在路由入口输入需求，缺信息时补齐字段，再进入目标页面。
8. 试穿页使用已保存搭配、上衣和人像。Mock 模式会显示提示，真实模式需要图片编辑及视觉检查均可调用。

## 已知验收限制

- 早期 `gpt-5.2` 的 `model_not_found` 和视觉聊天限流属于历史验收记录。改用 `gpt-6.2-sol` 后，文本调用、人物检测和三图成图质检均已实测通过。诊断中私有 key 曾误显示在工具记录，需要轮换该 key。
- `gpt-image-2` 已完成真实双图编辑验收，结果为 1,964,826 字节。完整独立 Worker 真实试穿 Job 的结果见下方真实模式验收记录。
- Edge 控制页可读取 DOM 并通过节点点击打开页面和提交推荐，当前控制页计时器出现超时。后端已确认该页面提交的推荐任务成功，页面轮询最终展示尚需结合前端自动测试核对。
- 验收数据使用合成图片并带本轮标记。本机验收会新增衣物、推荐、反馈、计划及收藏，回执保留创建 ID 和请求 ID。

## 当前验证

已在 Windows 本机启动并检查专用 pgvector 数据库、API、独立 polling Worker 和前端。`status` 验证三个进程身份和数据库运行状态。API 与前端健康代理均返回 HTTP 200。数据库迁移为 `0004`，衣物向量实际使用固定版本 CLIP，维度为 512。

从 `backend/` 执行完整业务验收。

```powershell
python scripts/acceptance_delivery.py --base-url http://127.0.0.1:8040 --user u_demo --timeout 120
```

2026-12-13 的本机完整运行 `bba1bb4653f6460ca91bf01d90e2febb` 退出码为 0。9 项检查通过，7 个异步任务成功，覆盖上传、识别、确认入库、偏好、灵感收藏、推荐保存、两次反馈记忆更新、三日规划和路由。画像版本从 1 增至 2，规划打包 5 件且上限为 5。回执保存在被 Git 忽略的 `backend/runtime/delivery-acceptance/`。

中转站使用项目所有者授权的本机私有配置。当前运行真实模式，文本、视觉模型为 `gpt-6.2-sol`，图像编辑模型为 `gpt-image-2`。后者已完成合成人像与上衣双图编辑，GPT 6.2 SOL 对人物检测和三图结果质检均返回通过。趋势模型抽取另有真实合成页面验收，返回 1 个带摘要且图片映射正确的案例。

后端当前全量回归结果为 446 passed、12 skipped、6 subtests passed。真实 CLIP 文本与 pgvector 专项另有 6 项通过，验证趋势向量回填、语义排序和跨用户隔离。前端 `npm run build`、`npm run format:check` 均通过，完整 Playwright 回归 22 项通过，其中新增功能 4 项。Playwright 使用请求拦截验证前端行为，本机真实 HTTP 业务验收由上述脚本另行完成。

启动入口帮助、PowerShell 参数转发、语法编译及进程身份校验均已通过。停止已验证能够回收本轮三个服务并保留数据库数据，随后 `demo --clip --weather hot` 重启成功。重启后完整业务验收再次 9 项通过，运行 ID 为 `ccd65c8ec5c443e78f757870a1b27d32`，回执位于同一运行时目录。

## GPT 6.2 SOL 与 image2 真实模式验收

2026-12-13 切换到 `gpt-6.2-sol` 文本及视觉、`gpt-image-2` 图像编辑，以独立 polling Worker 运行完整 HTTP 流程。

```powershell
python scripts/acceptance_delivery.py --timeout 900 --real-tryon
```

运行 `f04218163c024be08d3fa10231c520fa` 退出码为 0，10 项检查全部通过，8 个异步任务全部成功，包括 3 次真实服装识别、推荐、2 次反馈记忆、三日规划和真实试穿。推荐启用了模型上下文压缩及视觉复核。画像版本从 5 增至 6，三日规划打包 3 件且上限为 5。试穿经过人物检测、图像编辑和成图质检后保存为新图片，结果可读取和解码。

本轮使用 `hot` 固定天气和真实本地 CLIP，实时天气未在本轮验证。真实趋势抽取单独使用合成页面内容验证，未运行外部网站采集。实际交付数据库的 CLIP 语义检索与用户隔离专项另有 6 项通过。所有本轮验收新增数据保留在本机。

完整回执位于 `backend/runtime/delivery-acceptance/f04218163c024be08d3fa10231c520fa.json`，模型专项回执位于 `backend/runtime/delivery-private/model-choice-receipt.json`。这些运行时文件均被 Git 忽略。

可共享的8张合成图片、衣物标签、推荐结果、三日规划及10项验收摘要保存在 [真实模型验收素材](../demo-data/relay-acceptance-20261213/README.md)，随代码提交。数据中的图片引用使用相对路径，原验收 ID 可用于核对记录，在其他数据库上传图片后使用新生成的 ID。

## 本机真实模型（无需云端密钥）

上面两节依赖项目所有者授权的中转站。没有密钥时，也可以用**本机模型**跑真实链路：

```powershell
# 1) 本机装 Ollama 并拉模型（只需一次）
ollama pull qwen2.5:7b-instruct
ollama pull qwen2.5vl:7b

# 2) 套用预设（Ollama / LM Studio / 中转站三选一）
copy backend\.env.local-model.example backend\.env

# 3) 一条命令看「现在到底跑没跑真模型」
cd backend
python scripts\acceptance_models.py            # 能力矩阵 + 文本/视觉探针
python scripts\acceptance_models.py --full     # 再加「上传→识别→入库→推荐」整条链路
```

`acceptance_models.py` 的判定有三档：`REAL_MODEL`（至少一条链路真的调用了模型并通过结构校验）、
`OFFLINE_ONLY`（没有任何真实模型：离线演示合法，但不能代表项目完整能力）、`FAIL`（已配置但调用失败）。
回执默认写到 `docs/delivery/model-acceptance/model-acceptance.json`，只记录配置指纹，不含密钥。

前端的「服务状态」会按 `GET /healthz.capabilities` 显示当前是真实模型还是简化实现，不会无条件显示 Mock。

## 优化项验收

七项优化（中英标签匹配、真实模型、场景差异、前端视觉、自然语言理解、历史与页面状态、测试数据）的评估结论、
改动说明与验证结果见 [docs/delivery/optimizations/README.md](delivery/optimizations/README.md)。

```powershell
cd backend
python scripts\acceptance_optimizations.py     # 七项一键验收，回执写入 docs/delivery/optimizations/
python scripts\seed_demo.py --user u_demo --persona office --reset   # 24 件真实感演示衣橱
```
