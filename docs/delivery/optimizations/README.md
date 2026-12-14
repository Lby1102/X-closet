# 七项优化：评估结论、改动与验证

> 基线：`origin/main` @ `bef5c59`（已包含 PR #1–#21）
> 分支：`feat/opt-p0-p2-review`
> 验收脚本：`backend/scripts/acceptance_optimizations.py`（回执见同目录 `optimization-acceptance.json`）

## 一、先回答「这些点是否已经通过 PR 提交了」

对着最新 `main` 逐条核对的结果：

| 优先级 | 优化项 | 最新 main 的状态 | 依据 |
| --- | --- | --- | --- |
| P0 | 中英文颜色、风格标签匹配 | ❌ **未实现** | 全仓库没有标签词表/别名字典；`RuleBasedStylist` 用 `tag in liked` 精确比较，`planning._banned` 用 `set & set`，`services._filter_garments` 只做同语言子串匹配。中英文混排时偏好与禁忌都失效 |
| P0 | 接入真实 AI 模型进行本机体验 | 🟡 **部分实现** | PR #19/#20 已交付 `ModelGateway`、relay 配置与 `acceptance_delivery.py` 的真实模式验收；但**没有「不依赖云端 key 的本机模型」入口**，也没有自测「我现在到底跑没跑真模型」的脚本，前端还写死「Mock 联调」 |
| P1 | 增强不同场景的推荐差异 | ❌ **未实现** | `RuleBasedStylist` 完全忽略 `scene`：排序只看显式偏好与学习权重，理由文案也固定为「风格组合＋温度」，通勤/商务/休闲会返回同一句 |
| P1 | 优化前端视觉效果 | ❌ **未实现** | 界面直接显示 `garment_id`、`outfit_id`；导航叫「路由入口」；提示写「Mock 联调 · 未接入视觉模型」「试穿 handler 可能仍为 Mock」；错误框直接抛错误码；入库核对页是橙色系，与其余页面的草绿系割裂 |
| P1 | 改善自然语言理解 | ❌ **未实现** | 无文本模型密钥时 `classify()` 只做关键词分类并返回 `{}`，**一个参数都不抽**。所以「明天上海通勤穿什么」在没有 key 的机器上必然被追问城市/日期/场景 |
| P2 | 保存推荐历史和页面状态 | ❌ **未实现** | 全仓库无 `localStorage`/`sessionStorage`。推荐结果存在 `RecommendationPage` 内部 state，切页即卸载丢失，刷新连页面都回到衣橱 |
| P2 | 扩充真实服装测试数据 | ❌ **未实现** | `scripts/seed_demo.py` 只有 6 件英文标签单品，且图片是 260 字节的伪 JPEG 头 |

结论：**6 项未实现、1 项部分实现**，因此本次补全全部七项。

---

## 二、逐项改动

### P0-1 中英文颜色 / 风格标签匹配

新增 `app/shared/wardrobe_lexicon.py`（唯一真源的衣橱词表）：

* 颜色、风格、图案、版型四类桶，每桶收集中英同义词（`白色` ≡ `white`、`简约` ≡ `minimal` …）；
* 三档匹配分：**1.0 同义**、**0.5 同族**（`藏青` ~ `蓝色`、`business` ~ `commute`）、**0.0 无关**；
* 未收录的词退回「规范化字符串比较」，保证上线前后行为不退化（`clean` 这类扩展标签仍按自己算）；
* **不做破坏性改写**：只提供查询函数，存储层继续保存用户原始标签，02 契约与既有数据不变。

接入点：

| 位置 | 改前 | 改后 |
| --- | --- | --- |
| `tangruibin/adapters.py` `RuleBasedStylist` | 精确匹配 style_tags | `count_matches` / `weighted_preference_score`，按同义/同族折算 |
| `guozijun/planning.py` `_banned` | `set & set` | `lexicon.matches_any` |
| `tangruibin/services.py` `_filter_garments` | 同语言子串 | `lexicon.matches_any`（跨语言禁忌） |
| `tangruibin/integrations.py` 规划候选过滤 | 子串 | 同上 |
| `liuboyuan/memory.py` 禁忌优先级 | 精确 | 跨语言等价判断 |

### P0-2 接入真实 AI 模型（本机可跑）

现有模型网关（PR #19/#20）保留不动，补上「本机体验」缺的三块：

1. **`backend/.env.local-model.example`**：Ollama（`127.0.0.1:11434/v1`）、LM Studio（`127.0.0.1:1234/v1`）、云端中转站三套预设，含模型名、超时与能力开关。Ollama 的 OpenAI 兼容端点接受任意非空 key，因此**无需任何云端密钥**即可在本机跑真实模型。
2. **`backend/scripts/acceptance_models.py`**：一条命令输出「能力矩阵 + 真实往返探针」，判定 `REAL_MODEL` / `OFFLINE_ONLY` / `FAIL`，回执不含密钥。`--full` 会跑完「上传 → 识别 → 确认入库 → 生成搭配」整条链路。
3. 前端把能力写进界面：底部「服务状态」按 `/healthz.capabilities` 显示「真实识别模型 / 简化识别」等，不再无条件写死 Mock。

### P1-3 不同场景的推荐差异

`RuleBasedStylist` 排序键改为三段式 `(显式偏好, 学习权重, 场景亲和)`：

* 用户明确要求的仍然最高（02 契约）；
* 反馈学到的权重次之；
* **场景亲和只在打平时决定选哪一件**，不会盖过用户自己说过的话。

理由文案改为「场景 + 天气 + 选品依据」，并按每套搭配自己的单品生成（同一次推荐里的两套理由不再重复）。实测三场景示例：

```
commute  白色上衣（简约）+ 黑色下装（商务）
         通勤场景（体感 36℃、降雨 0%）｜优先利落、方便走动与久坐办公的简约单品：白色上衣（简约）、黑色下装（商务）
business 藏青上衣（商务）+ 黑色下装（商务）
         商务场景（体感 36℃、降雨 0%）｜优先正式感与利落轮廓，避免过于休闲的单品：藏青上衣（商务）、黑色下装（商务）
casual   灰色上衣（休闲）+ 灰色下装（休闲）
         休闲场景（体感 36℃、降雨 0%）｜优先放松舒适的日常单品，弱化正式感：灰色上衣（休闲）、灰色下装（休闲）
```

### P1-4 前端视觉效果

统一的视觉系统（草绿 + 米纸 + 一个赭石强调色，强调色只用在「待确认入库」这类瞬时状态）：

* **去掉内部编号**：衣橱卡片不再显示 `garment_id`，搭配卡不再显示 `outfit_id`，改成「方案 A / 方案 B」+ 单品中文摘要（编号保留在 `data-garment-id` / `data-outfit-id` 供自动化使用）；
* **去掉技术术语**：「路由入口」→「智能助手」，「Mock 联调 · 未接入视觉模型」→「简化识别 · 未接入视觉模型」，「试穿 handler 可能仍为 Mock」→ 由服务状态自动判断，「记忆版本 3」→「偏好版本 3」；
* 错误提示先说人话，错误码降级成小字（`错误码 X · req_id`，自动化断言仍可用）；
* 入库核对页从橙色系并入同一套草绿/米纸配色，主按钮、焦点环、卡片圆角与阴影全部统一；
* 搭配卡改为「方案标签 + 大图 + 单品摘要 + 理由」，移动端三列图不塌。

### P1-5 改善自然语言理解

新增 `app/hezisen/nlu.py`（规则抽取，不需要模型密钥）：

* 城市：常见城市表 + `从A到B` 取目的地 + `X市` 后缀 + 出行语境启发式（带「公司/学校/家」等黑名单，避免误判）；
* 日期：今天/明天/后天/大后天、N 天后、下周一/周三、周末、`2026-12-25`、`12月20日`、`12/30`；
* 场景：通勤 / 商务 / 休闲的常见说法；
* 行李上限（最多 5 件）与行程时长（三天 / 一周）。

同时修掉两个真实缺陷：

1. **关键词误判**：原来的关键词按列表顺序做子串匹配，导致「面**试穿**什么」被判成**试穿**。改为「命中位置最靠前优先，同位置取更长的词」，并补齐「面试 / 见客户 / 上班 / 逛街 / 约会」等推荐类关键词。
2. **补问重复**：`question_for` 现在会复述已知字段、只问缺的那一个（`已记下城市、场景，请再告诉我日期。`）；`days` 与 `date` 不再在同一条补问里重复出现。

另外：城市/日期/场景都说全但没说动作时，按「要推荐」处理，不再反问「你想让我做什么」；多日规划没说件数时默认 5 件，不为此单独补问。

### P2-6 推荐历史与页面状态

新增 `frontend/src/persistence.ts`（版本化键 + 全量 try/catch + 最近 8 条上限）：

* 页面位置落盘，刷新后停留在原页面；
* 推荐结果提到 `App` 层并落盘，**切页不再丢失**，反馈页/试穿页始终拿得到当前搭配；
* 推荐表单落盘（城市/日期/场景/描述），刷新后继续改；
* 「最近推荐」历史可点开任意一条回看（场景、城市、日期、套数、相对时间），可一键清空。

后端本来就支持 `GET /recommendations/{id}`，因此历史条目只存 ID 与快照，避免重复请求。

### P2-7 扩充真实服装测试数据

`scripts/seed_demo.py` 重写：

* 三个人设：`office` 通勤职场（24 件）、`campus` 校园休闲（21 件）、`traveler` 旅行度假（18 件）；
* 每个品类都有足够选择（office：上衣 6 / 下装 5 / 连衣裙 3 / 鞋履 4 / 外套 6），三个场景都能配出完整且互不相同的搭配；
* 风格标签**中英混排**（`简约` 与 `minimal` 同时出现），正好压测 P0-1 的归一化；
* 图片用 Pillow 现场绘制平铺图（按真实色值 + 品类轮廓 + 条纹/格纹/碎花纹理，640×640 可解码 JPEG），前端看起来像一组服装照片；
* 新增 `--persona`、`--reset`、`--weather`；`--user` 默认 `u_demo`（与前端默认账号一致）。

```powershell
cd backend
python scripts/seed_demo.py --user u_demo --persona office --reset
```

---

## 三、验证

### 1. 后端全量回归

```
550 passed, 12 skipped, 6 subtests passed, 1 failed
```

新增 105 个用例（445 → 550）：`test_wardrobe_lexicon.py`（32）、`test_nlu_extraction.py`（49）、
`test_seed_demo.py`（15）、`test_scene_recommendation.py`（9）。

唯一失败的 `test_trend_semantic.py::test_real_text_vector_is_unit_normalized`
在本分支改动**之前**就失败：它需要本机已缓存的真实文本向量模型，本机没有缓存
（`EmbeddingUnavailable`）。属于既有环境限制，与本次改动无关。

### 2. 前端

```
npm run build        ✓（tsc --noEmit + vite build）
npm run format:check ✓
npx playwright test  ✓ 25 passed
```

新增 `tests/optimization.spec.ts`（3 项）：切页/刷新后结果仍在、历史可点开且界面无内部编号、
智能助手把识别出的条件带进推荐页。同时更新了因文案变化而需要同步的 4 项既有断言。

### 3. 七项一键验收

```powershell
cd backend
python scripts\acceptance_optimizations.py
```

```
[PASS] P2-7 扩充真实服装测试数据       24 件（上衣 6 / 下装 5 / 连衣裙 3 / 鞋履 4 / 外套 6）
[PASS] P0-1 中英文颜色/风格标签匹配    中文偏好命中英文标签单品
[PASS] P0-1b 中文禁忌过滤英文标签单品  5 件黑色单品全部被过滤
[PASS] P1-3 不同场景的推荐差异         3 套不同搭配、3 条不同理由
[PASS] P1-5 改善自然语言理解           完整句子不再补问；缺项只问缺的那一个；「三天」铺成 3 天
[PASS] P2-6 推荐结果可回查             rec_06fea42ada03 回查 2 套搭配
[SKIP] P0-2 接入真实 AI 模型           本机未配置模型密钥（离线演示合法）
[PASS] P1-4 前端视觉效果               由 Playwright + build + format 覆盖
判定：PASS
```

### 4. 真实模型链路（用本机 stub 网关验证接线）

本机无外网/无密钥，因此用**本地 OpenAI 兼容 stub 服务**验证了整条真实 HTTP 链路
（真实 httpx 请求、真实 JSON 解析、真实标签校验，只有模型权重是假的）：

```
[pass] text        model=stub-text elapsed_s=0.53 keys=['ok','style']
[pass] intent_route engine=model action=recommend arguments={'city':'上海','date':'2026-12-16','scene':'business'}
[pass] vision      model=stub-vision category=top color=白色 warmth=light style_tags=['简约','通勤']
[pass] full_flow   engine=model recognized=top outfits=1
判定：REAL_MODEL
```

换成真实模型只需：`cp backend/.env.local-model.example backend/.env`，
选一组预设并 `python scripts/acceptance_models.py --full`。

本机离线状态的模型体检回执：[`../model-acceptance/model-acceptance.json`](../model-acceptance/model-acceptance.json)
（判定 `OFFLINE_ONLY`：如实记录「这台机器没配模型」，而不是把规则结果当成模型能力）。

---

## 四、改动文件

**新增**

```
backend/app/shared/wardrobe_lexicon.py     中英双语标签词表与匹配
backend/app/hezisen/nlu.py                 中文参数抽取
backend/.env.local-model.example           本机真实模型配置模板
backend/scripts/acceptance_models.py       真实模型接入验收
backend/scripts/acceptance_optimizations.py 七项优化验收
backend/tests/test_wardrobe_lexicon.py
backend/tests/test_nlu_extraction.py
backend/tests/test_scene_recommendation.py
backend/tests/test_seed_demo.py
frontend/src/persistence.ts                本地状态与历史
frontend/tests/optimization.spec.ts
docs/delivery/optimizations/               本报告 + 验收回执
```

**修改**

```
backend/app/tangruibin/adapters.py        场景亲和排序 + 双语偏好 + 场景化理由
backend/app/tangruibin/services.py        跨语言禁忌过滤
backend/app/tangruibin/integrations.py    规划候选跨语言过滤
backend/app/guozijun/planning.py          禁忌命中改用词表
backend/app/liuboyuan/memory.py           禁忌优先级的跨语言比较
backend/app/hezisen/routing.py            关键词优先级 + 参数抽取 + 补问文案
backend/scripts/seed_demo.py              三套人设 63 件真实感数据
frontend/src/App.tsx / ImportPanel.tsx / components/FeaturePrimitives.tsx
frontend/src/pages/{RecommendationPage,UtilityPages,PlanningFeedbackPages,PreferencesPage}.tsx
frontend/src/style.css / styles/features.module.css
frontend/tests/{features,photoColor,pr1}.spec.ts
.gitignore
```

## 五、仍然存在的限制（如实说明）

1. **真实模型需要你自己的 key**：本机无法联网、也没有密钥，所以 P0-2 的真实模型往返用 stub 网关验证接线；真实模型本身需要在你的机器上跑 `acceptance_models.py` 确认。项目已有 relay 私有配置的那台机器可以直接 `REAL_MODEL`。
2. **CLIP 文本向量**：`test_trend_semantic.py` 需要本机缓存模型，本次未下载，仍为既有失败项。
3. **场景差异依赖标签质量**：场景亲和只在「显式偏好与学习权重打平」时生效（这是为了不覆盖用户明确表达）。如果某位用户的衣橱里所有单品标签完全相同、或显式偏好只命中一件，那么各场景会选出同一件——这是正确的语义，但看起来差异不大；此时理由文案仍会按场景区分。
4. **历史记录是本地快照**：只保留最近 8 条、存在浏览器 localStorage 里，不跨设备同步；清空浏览器数据即丢失（服务端 `GET /recommendations/{id}` 仍可回查）。
