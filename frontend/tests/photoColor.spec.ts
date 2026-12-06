import { expect, test } from '@playwright/test';
import type { Page, Route } from '@playwright/test';
import { image, job, ok, stub } from './fixtures';

// Deliberately return the same hash-Mock value (white) for every input.
function mockAnalysis(key: string, route: Route) {
  if (key === 'POST garments:analyze')
    return ok(route, job('succeeded'), 202, { Server: 'X-Closet-Mock/1.0 Python/3' });
}

async function uploadColors(page: Page, background: string | null, left: string, right = left) {
  const data = await page.evaluate(
    ({ background, left, right }) => {
      const canvas = document.createElement('canvas');
      canvas.width = canvas.height = 96;
      const ctx = canvas.getContext('2d')!;
      if (background) {
        ctx.fillStyle = background;
        ctx.fillRect(0, 0, 96, 96);
      }
      ctx.fillStyle = left;
      ctx.fillRect(24, 16, 24, 64);
      ctx.fillStyle = right;
      ctx.fillRect(48, 16, 24, 64);
      return canvas.toDataURL('image/png').split(',')[1];
    },
    { background, left, right },
  );
  // The name is identical to the built-in sample; only the pixels differ.
  await page
    .getByLabel('衣物照片')
    .setInputFiles({ name: '示例上衣.png', mimeType: 'image/png', buffer: Buffer.from(data, 'base64') });
}

test('Mock 示例：不做手动改色即可确认灰蓝，不写入模拟标签', async ({ page }) => {
  const items: object[] = [];
  await stub(page, (key, route) => {
    if (key === 'POST garments') {
      const body = route.request().postDataJSON();
      expect(body.tags).toEqual({
        category: 'top',
        color: '灰蓝',
        pattern: null,
        fit: null,
        warmth: null,
        style_tags: [],
      });
      const item = { ...image, garment_id: 'g_blue', tags: body.tags };
      items.push(item);
      return ok(route, item, 201);
    }
    if (key === 'GET garments') return ok(route, { items });
    return mockAnalysis(key, route);
  });
  await page.getByRole('button', { name: '用示例上衣' }).click();
  const color = page.getByLabel('颜色', { exact: true });
  await expect(color).toHaveValue('灰蓝');
  await expect(color).toHaveAccessibleDescription(/照片像素估算/);
  await expect(page.getByText('Mock 联调 · 未接入视觉模型')).toBeVisible();
  const confirm = page.getByRole('button', { name: '确认入库' });
  await confirm.click();
  expect(items).toHaveLength(0); // The Mock category must not silently validate the form.
  await page.getByLabel('类别').selectOption('top');
  await confirm.click();
  await expect(page.getByRole('heading', { name: '灰蓝 · 上衣' })).toBeVisible();
  await page.reload();
  await expect(page.getByRole('heading', { name: '灰蓝 · 上衣' })).toBeVisible();
});

for (const { title, background, left, right, expected } of [
  { title: '浅底红衣', background: '#f5f5f5', left: '#c52938', expected: '红色' },
  { title: '深底白衣', background: '#303234', left: '#f4f4f4', expected: '白色' },
  { title: '透明底绿衣', background: null, left: '#248342', expected: '绿色' },
  { title: '红蓝各半，没有单一主色', background: '#eee', left: '#c52938', right: '#244abc', expected: '' },
  { title: '白底无可分辨衣物', background: '#fff', left: '#fff', expected: '' },
]) {
  test(`Mock 上传像素：${title}`, async ({ page }) => {
    await stub(page, mockAnalysis);
    await uploadColors(page, background, left, right);
    const color = page.getByLabel('颜色', { exact: true });
    await expect(color).toHaveValue(expected);
    await expect(color).toHaveAccessibleDescription(expected ? /照片像素估算/ : /无法可靠估算.*手动填写/);
  });
}

test('Mock 图片无法解码时不回填 white，必填颜色可手动补录', async ({ page }) => {
  await stub(page, mockAnalysis);
  await page
    .getByLabel('衣物照片')
    .setInputFiles({ name: '损坏.png', mimeType: 'image/png', buffer: Buffer.from('not a png') });
  const color = page.getByLabel('颜色', { exact: true });
  await expect(color).toHaveValue('');
  await expect(color).toHaveAccessibleDescription(/无法可靠估算/);
  await page.getByLabel('类别').selectOption('top');
  await page.getByRole('button', { name: '确认入库' }).click();
  expect(await color.evaluate((el: HTMLInputElement) => el.validity.valueMissing)).toBe(true);
  await color.fill('米白');
  await expect(color).toHaveAccessibleDescription(/手动填写/);
  await expect(color).toHaveValue('米白');
});
