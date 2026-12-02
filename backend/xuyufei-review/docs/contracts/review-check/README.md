# 推荐草案复核样例 v1

徐宇飞提供，供唐睿彬核对推荐草案的生成与修订；郭子骏的多日规划也使用同一复核函数。**契约样例和生产侧 `review.check` 的本地规则实现已在本分支提供；样例衣橱仍是合成数据，不代表已接入真实数据库。**

[review-check.v1.json](review-check.v1.json) 可单独转发。每例的 `input` 都是 `review.check(user_id, draft, weather, profile)` 的完整入参；`expected` 是返回结构的 JSON 表示，不包 HTTP 的 `data`。文件外层的 `confirmed_wardrobe_by_user` 供测试替代衣橱查询：按 `input.user_id` 取该用户已确认的 `Garment[]`，不作为第五个参数。图像路径是占位符，不需要访问。

| 样例 | 草案与衣橱 | 期望与推荐方动作 |
| --- | --- | --- |
| `A_pass` | 体感 26°C、无雨；用户避开格纹。上衣、下装、鞋都已确认入库，均为轻薄纯色单品。 | `passed: true, issues: []`，唐才能保存这份草案。 |
| `B_reject` | 只把鞋的 ID 从 `g_fx_shoes` 换为查不到的 `g_fx_missing`；搭配理由和其他输入保持原样。 | `passed: false`，唯一的 `issue` 指明 `g_fx_missing` 和找不到的原因。唐不保存，按问题替换后再调复核。 |

人工走一遍修订：从 B 开始，按 `issues[0].garment_id` 定位问题，换回 `g_fx_shoes` 后输入应与 A 完全相同。`reason` 供解释，不用匹配固定文案。按团队 v1 约定最多修订一次；第二次复核仍失败时由推荐任务报 `NO_VALID_OUTFIT`，不是由 `review.check` 返回这个错误码。

在 `backend/xuyufei-review` 下运行 `python -B docs/contracts/review-check/test_fixture.py -v`，它只校验样例的字段形状与 A/B 关系；再运行 `python -m unittest discover -s tests -v` 和 `python scripts/run_contract.py` 验证本分支的实际 `review.check`。本地 runner 使用合成适配器，不调用真实后端、图片模型或数据库，因此不代表推荐端已经完成联合联调。
