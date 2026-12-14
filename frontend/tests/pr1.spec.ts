import { expect, test } from '@playwright/test';

test('PR #1 独立 Mock：浏览器经同源代理从上传走到刷新回查', async ({ page }, testInfo) => {
  const errors: string[] = [];
  page.on('pageerror', (e) => errors.push(e.message));
  const calls: string[] = [];
  const origin = 'http://127.0.0.1:15173';
  page.on('request', (r) => {
    if (r.url().includes('/api/v1/')) {
      expect(new URL(r.url()).origin).toBe(origin);
      calls.push(`${r.method()} ${new URL(r.url()).pathname}`);
    }
  });
  await page.goto('/');
  await expect(page.getByText('衣架还是空的')).toBeVisible();
  await page.screenshot({ path: testInfo.outputPath('01-empty.png'), fullPage: true });
  await page.getByRole('button', { name: '用示例上衣' }).click();
  const color = page.getByLabel('颜色', { exact: true });
  await expect(page.getByText('简化识别 · 未接入视觉模型')).toBeVisible();
  await expect(color).toHaveValue('灰蓝'); // Check the automatic suggestion BEFORE any manual edits.
  await expect(color).toHaveAccessibleDescription(/照片像素估算/);
  await expect(page.getByLabel('类别')).toHaveValue('');
  await page.screenshot({ path: testInfo.outputPath('02-review.png'), fullPage: true });
  await page.getByLabel('类别').selectOption('top');
  await color.fill('雾蓝');
  await expect(color).toHaveAccessibleDescription(/手动填写/);
  await page.getByRole('button', { name: '刷新' }).click();
  await expect(page.getByText('衣架还是空的')).toBeVisible();
  expect(calls).not.toContain('POST /api/v1/garments');
  await expect(color).toHaveValue('雾蓝');
  const saved = page.waitForResponse(
    (r) => r.request().method() === 'POST' && new URL(r.url()).pathname === '/api/v1/garments',
  );
  await page.getByRole('button', { name: '确认入库', exact: true }).click();
  const response = await saved;
  expect(response.status()).toBe(201);
  const item = (await response.json()).data;
  expect(item.tags).toEqual({
    category: 'top',
    color: '雾蓝',
    pattern: null,
    fit: null,
    warmth: null,
    style_tags: [],
  });
  await expect(page.getByRole('heading', { name: '雾蓝 · 上衣' })).toBeVisible();
  // 界面里只展示可读的衣物描述，内部编号放在 data 属性上供自动化使用。
  await expect(page.locator(`[data-garment-id="${item.garment_id}"]`)).toHaveCount(1);
  await expect(page.getByText(item.garment_id, { exact: true })).toHaveCount(0);
  await page.screenshot({ path: testInfo.outputPath('03-saved.png'), fullPage: true });
  await page.reload();
  await expect(page.getByRole('heading', { name: '雾蓝 · 上衣' })).toBeVisible();
  await expect(page.locator(`[data-garment-id="${item.garment_id}"]`)).toHaveCount(1);
  expect(calls).toContain('POST /api/v1/images');
  expect(calls).toContain('POST /api/v1/garments:analyze');
  expect(calls.some((k) => k.startsWith('GET /api/v1/jobs/'))).toBe(true);
  expect(calls.filter((k) => k === 'POST /api/v1/garments')).toHaveLength(1);
  expect(errors).toEqual([]);
  await page.setViewportSize({ width: 390, height: 844 });
  await expect(page.getByRole('img', { name: /雾蓝衣物/ })).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  await page.screenshot({ path: testInfo.outputPath('04-mobile.png'), fullPage: true });
});
