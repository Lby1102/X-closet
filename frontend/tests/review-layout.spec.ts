import { expect, test } from '@playwright/test';
import type { Locator, Page } from '@playwright/test';
import { job, ok, stub } from './fixtures';

async function review(page: Page) {
  await stub(page, (key, route) =>
    key === 'POST garments:analyze'
      ? ok(route, job('succeeded'), 202, { Server: 'X-Closet-Mock/1.0' })
      : undefined,
  );
  await page.getByRole('button', { name: '用示例上衣' }).click();
  await expect(page.getByText('待确认入库')).toBeVisible();
  await page.mouse.move(1, 1);
  const panel = page.getByRole('region', { name: '单品入库' });
  return {
    panel,
    image: panel.getByRole('img', { name: '本次选择的衣物', exact: true }),
    form: panel.locator('form'),
    collection: page.getByRole('region', { name: '已入库衣物' }),
  };
}

const rect = (locator: Locator) => locator.evaluate((el) => el.getBoundingClientRect().toJSON() as DOMRect);

test('核对桌面：大图和表单同排，都在入库区域内，不压住衣橱；减少动效时不倾斜', async ({ page }) => {
  const { panel, image, form, collection } = await review(page);
  const card = panel.locator('.photo-card');
  for (const width of [1201, 1280, 1440]) {
    await page.setViewportSize({ width, height: 900 });
    await expect(card).toHaveCSS('transform', 'none');
    const [photo, editor, intake, list] = await Promise.all([image, form, panel, collection].map(rect));
    expect(Math.abs(photo.width - 480)).toBeLessThanOrEqual(3); // Allow the card border.
    expect(Math.abs(photo.height - (photo.width * 4) / 3)).toBeLessThanOrEqual(2);
    expect(editor.left).toBeGreaterThan(photo.right);
    expect(Math.abs(editor.top - photo.top)).toBeLessThan(3);
    expect(editor.width).toBeGreaterThan(320);
    expect(editor.right).toBeLessThanOrEqual(intake.right);
    expect(list.top).toBeGreaterThanOrEqual(intake.bottom);
  }
  await page.emulateMedia({ reducedMotion: 'no-preference' });
  await image.hover();
  await expect(card).not.toHaveCSS('transform', 'none');
  await page.emulateMedia({ reducedMotion: 'reduce' });
  await expect(card).toHaveCSS('transform', 'none');
});

test('核对窄屏：照片在上、表单在下，无横向溢出，可用键盘改标签并放弃', async ({ page }) => {
  const { image, form, panel, collection } = await review(page);
  await page.emulateMedia({ reducedMotion: 'reduce' });
  for (const width of [1200, 1024, 768, 390, 320]) {
    await page.setViewportSize({ width, height: 844 });
    const [photo, editor, intake, list] = await Promise.all([image, form, panel, collection].map(rect));
    expect(editor.top).toBeGreaterThan(photo.bottom);
    expect(editor.left).toBeGreaterThanOrEqual(intake.left);
    expect(editor.right).toBeLessThanOrEqual(intake.right);
    expect(list.top).toBeGreaterThanOrEqual(intake.bottom);
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  }
  const category = panel.getByLabel('类别');
  await category.focus();
  await page.keyboard.press('ArrowDown');
  await expect(category).toHaveValue('top');
  await page.keyboard.press('Tab');
  await expect(panel.getByLabel('颜色', { exact: true })).toBeFocused();
  await panel.getByRole('button', { name: '放弃本次导入' }).press('Enter');
  await expect(page.getByRole('button', { name: '用示例上衣' })).toBeVisible();
  await expect(collection.getByText('衣架还是空的')).toBeVisible();
});
