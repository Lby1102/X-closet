# 可引用案例与限制

## 个性化效果与开发改进是两组不同的对照

**固定版本，改变输入。** 上海、通勤、同一天、同一批 15 件衣物，晴热模拟天气。基础第一套是蓝衬衫、灰裤和棕色乐福鞋。加“想穿绿色上衣”，第一套只换掉上衣，另一套可配浅灰白裤。本次要求不自动成为长期偏好。[结果对比](green-comparison.png)。页面截图是另一轮布局复测，不要把不同运行编号说成同一次调用。

**固定输入，改变版本。** 同一组 15 个场景跑三轮，每轮 14 个请求生成并保存，1 个刻意排除全部可用裤子的请求无解，系统可解释、恢复。绿上衣要求从 2 套中 1 套满足变为 2 套都满足。商务三次有解请求中，全套均有商务或正式标签的方案从 2/6 变成 3/3，代价是减少了备选。样本与分母必须保留，不能写成模型准确率或用户满意度。[分轮统计](comparison.json)

**运行边界。** 这是本地规则推荐、固定天气、人工核对标签的案例。团队真实模型与 CLIP 验收使用另一批合成素材，见团队仓库 `demo-data/relay-acceptance-20261213/`。徐侧早期两个真实推荐请求失败，不能宣称本地真实服务已恢复。联网天气也单独测试，未验证保暖、尺码或长期学习效果。

**试穿。** 模特为合成图。现有样例来自手动外部生成，裤色可以比较，不预测实际合身度。原型离线验证了人像、上衣、裤子和鞋四张输入的顺序、回读及防重复提交，未在本地通过付费接口生成整套结果。需配置兼容的四图编辑和五图复核服务、开启能力、联调后才可评估实时生成。含外套的四件套不在本原型范围。

**工程测试。** 历史记录：前端默认 39 项通过（含替身）；后端选定 135 项和 4 个子测试通过，不代表全量。早期全量测试有一项 CLIP 文本缓存失败，未确认消除。界面 7 个入口共 8 个画面，4 个视口共 32 个组合，无页面横向溢出。[布局前](before.json) / [布局后](after.json)。这些是已有测试，不是合入新主线后的结果。

## English wording for the report

We ran the same 15 scenarios on a manually tagged wardrobe using fixed weather and local rules. In a commuting example, adding a request for a green shirt changed the top while preserving the trousers and shoes in the first outfit. In a separate iteration test, both proposed outfits respected the green-top request after revision, compared with one of two before. Stricter occasion checks reduced the number of business alternatives. These checks evaluate constraint handling, not user satisfaction. The full-outfit images were externally generated examples, not live outputs from the local application.

## 图像来源

衣物与鞋：[逐件署名](../03-wardrobe/照片来源与标签.md)。Alexey Grigorev 及贡献者，Clothing Dataset，CC0 1.0；© Amazon.com，Amazon Berkeley Objects，CC BY 4.0。做过去背景、缩放、拼排及试穿参考。模特：[Glance VTON Synthetic Dataset (2026)](https://huggingface.co/datasets/glanceai/VTON-Synthetic-Pairs)，`mens-lowerwear/test` 索引 33，[CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)，Duff, Gupta & Anderson (2026), *Synthetic Data for Virtual Try-On: Methodology and Lessons Learned*。A/B 为基于模特与单品的外部 AI 改编，展示图有缩放、压缩与拼排。团队既有上衣样例见仓库验收资料。
