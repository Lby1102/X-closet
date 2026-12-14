import { expect, test } from '@playwright/test';
import { image, ok, stub } from './fixtures';

const garment = {
  ...image,
  garment_id: 'g_top',
  tags: { category: 'top', color: 'navy', style_tags: ['通勤'] },
};
const bottom = {
  ...image,
  image_id: 'img_bottom',
  garment_id: 'g_bottom',
  tags: { category: 'bottom', color: 'black', style_tags: ['商务'] },
};
const outfit = {
  outfit_id: 'outfit_saved',
  garment_ids: [garment.garment_id, bottom.garment_id],
  reason: '通勤场景：优先利落的简约单品',
};
const recommendationJob = (id: string, outfits: object[]) => ({
  job_id: `job_${id}`,
  type: 'recommendation',
  status: 'succeeded',
  stage: 'done',
  result: { recommendation_id: id, outfits, warnings: [] },
  error: null,
  warnings: [],
});

test('推荐结果切换页面后不丢，刷新后仍在推荐页并能继续反馈', async ({ page }) => {
  await page.route('**/healthz', (route) => route.fulfill({ json: { status: 'ok' } }));
  await stub(page, (key, route) => {
    if (key === 'GET garments') return ok(route, { items: [garment, bottom] });
    if (key === 'POST recommendations') return ok(route, recommendationJob('rec_keep', [outfit]), 202);
    return undefined;
  });

  await page.getByRole('button', { name: '推荐', exact: true }).click();
  await page.getByRole('button', { name: '生成推荐' }).click();
  await expect(page.getByText('方案 A')).toBeVisible();

  // 切到别的页面再回来：结果还在（之前会随组件卸载消失）。
  await page.getByRole('button', { name: '反馈', exact: true }).click();
  await expect(page.getByText('通勤场景：优先利落的简约单品')).toBeVisible();
  await page.getByRole('button', { name: '推荐', exact: true }).click();
  await expect(page.getByText('方案 A')).toBeVisible();

  // 刷新：页面位置和结果都应恢复。
  await page.reload();
  await expect(page.getByText('方案 A')).toBeVisible();
  await expect(page.getByRole('button', { name: '生成推荐' })).toBeVisible();

  // 恢复的结果可以直接用来提交反馈。
  await page.getByRole('button', { name: '反馈', exact: true }).click();
  await expect(page.getByRole('button', { name: '喜欢', exact: true })).toBeVisible();
});

test('最近推荐记录可点开，界面不展示内部编号', async ({ page }) => {
  let count = 0;
  await page.route('**/healthz', (route) => route.fulfill({ json: { status: 'ok' } }));
  await stub(page, (key, route) => {
    if (key === 'GET garments') return ok(route, { items: [garment, bottom] });
    if (key === 'POST recommendations') {
      count += 1;
      return ok(
        route,
        recommendationJob(`rec_${count}`, [
          { ...outfit, outfit_id: `outfit_${count}`, reason: `第 ${count} 次推荐理由` },
        ]),
        202,
      );
    }
    return undefined;
  });

  await page.getByRole('button', { name: '推荐', exact: true }).click();
  await page.getByRole('button', { name: '生成推荐' }).click();
  await expect(page.getByText('第 1 次推荐理由')).toBeVisible();
  await page.getByRole('button', { name: '生成推荐' }).click();
  await expect(page.getByText('第 2 次推荐理由')).toBeVisible();

  const history = page.getByRole('list', { name: '最近推荐' }).getByRole('button');
  await expect(history).toHaveCount(2);

  // 点开更早的那条，结果切换回第一次的搭配。
  await history.nth(1).click();
  await expect(page.getByText('第 1 次推荐理由')).toBeVisible();
  await expect(page.getByText('第 2 次推荐理由')).toHaveCount(0);

  // 内部编号不应作为可见文案出现，只保留在 data 属性里。
  await expect(page.getByText('outfit_1', { exact: true })).toHaveCount(0);
  await expect(page.getByText('g_top', { exact: true })).toHaveCount(0);
  await expect(page.locator('[data-outfit-id]')).not.toHaveCount(0);
});

test('智能助手把识别出的条件带进推荐页，不用重新填一遍', async ({ page }) => {
  await page.route('**/healthz', (route) => route.fulfill({ json: { status: 'ok' } }));
  await stub(page, (key, route) => {
    if (key === 'GET garments') return ok(route, { items: [garment, bottom] });
    if (key === 'POST assistant/route')
      return ok(route, {
        action: 'recommend',
        arguments: { city: '杭州', date: '2026-12-20', scene: 'business' },
        missing_fields: [],
        question: null,
      });
    return undefined;
  });

  await page.getByRole('button', { name: '智能助手' }).click();
  await page.getByLabel('需求').fill('12月20日杭州见客户穿什么');
  await page.getByRole('button', { name: '识别需求' }).click();
  await expect(page.getByText('生成推荐').first()).toBeVisible();
  await page.getByRole('button', { name: /带这些条件去/ }).click();

  await expect(page.locator('input[name="city"]')).toHaveValue('杭州');
  await expect(page.locator('select[name="scene"]')).toHaveValue('business');
  await expect(page.locator('input[name="date"]')).toHaveValue('2026-12-20');
});
