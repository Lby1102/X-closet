import { expect, test } from '@playwright/test';
import { bad, image, job, ok, sample, selectPhoto, stub, tags } from './fixtures';

test('手机端：空衣橱可用，格式、大小和空文件都在上传前拦截', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  let uploads = 0;
  await stub(page, (key) => {
    if (key === 'POST images') uploads++;
    return undefined;
  });
  await expect(page.getByRole('heading', { name: '衣架还是空的' })).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  const input = page.locator('input[type=file]');
  await input.setInputFiles({ name: 'note.txt', mimeType: 'text/plain', buffer: Buffer.from('x') });
  await expect(page.getByRole('alert')).toContainText('JPG 或 PNG');
  await input.setInputFiles({ ...sample, buffer: Buffer.alloc(10 * 1024 * 1024 + 1) });
  await expect(page.getByRole('alert')).toContainText('超过 10 MB');
  await input.setInputFiles({ ...sample, buffer: Buffer.alloc(0) });
  await expect(page.getByRole('alert')).toContainText('空文件');
  expect(uploads).toBe(0);
});

test('只在确认时保存，提交所有标签，刷新后以服务端列表为准', async ({ page }) => {
  const garments: object[] = [];
  const posts: object[] = [];
  const polls: number[] = [];
  let time = 0;
  await stub(page, (key, route) => {
    expect(route.request().headers()['x-user-id']).toBe('u_demo');
    if (key === 'GET garments') return ok(route, { items: garments });
    if (key === 'POST garments:analyze') {
      time = Date.now();
      expect(route.request().headers()['idempotency-key']).toBeTruthy();
    }
    if (key === 'GET jobs/job_01') {
      polls.push(Date.now());
      return ok(route, job(polls.length === 1 ? 'running' : 'succeeded'));
    }
    if (key === 'POST garments') {
      const payload = route.request().postDataJSON();
      posts.push(payload);
      const g = { ...image, garment_id: 'g_test', tags: payload.tags };
      garments.push(g);
      return ok(route, g, 201);
    }
  });
  // Same PNG as the Mock path, but an unmarked backend: preserve its actual response, even white.
  await page.getByRole('button', { name: '用示例上衣' }).click();
  const color = page.getByLabel('颜色', { exact: true });
  await expect(color).toHaveValue('white');
  await expect(color).toHaveAccessibleDescription(/后端接口/);
  await expect(page.getByText(/未接入视觉模型/)).toHaveCount(0);
  expect(polls).toHaveLength(2);
  expect(polls[0] - time).toBeGreaterThanOrEqual(1850);
  expect(polls[1] - polls[0]).toBeGreaterThanOrEqual(1850);
  await expect(page.getByRole('heading', { name: '衣架还是空的' })).toBeVisible();
  expect(posts).toEqual([]);
  await page.getByLabel('颜色', { exact: true }).fill('雾蓝');
  await page.getByLabel('类别').selectOption('outerwear');
  await page.getByRole('button', { name: '确认入库', exact: true }).click();
  await expect(page.getByRole('heading', { name: '雾蓝 · 外套' })).toBeVisible();
  expect(posts).toEqual([
    { image_id: image.image_id, tags: { ...tags, color: '雾蓝', category: 'outerwear' } },
  ]);
  await page.reload();
  await expect(page.getByRole('heading', { name: '雾蓝 · 外套' })).toBeVisible();
});

test('提交重试复用幂等键；查询失败只重查同一个 Job', async ({ page }) => {
  const keys: string[] = [];
  let uploads = 0,
    polls = 0;
  await stub(page, (key, route) => {
    if (key === 'POST images') uploads++;
    if (key === 'POST garments:analyze') {
      keys.push(route.request().headers()['idempotency-key']);
      return keys.length === 1 ? bad(route) : ok(route, job('queued'), 202);
    }
    if (key === 'GET jobs/job_01' && ++polls === 1) return bad(route);
  });
  await selectPhoto(page);
  const retry = page.getByRole('button', { name: '重试识别' });
  await retry.click();
  await expect(page.getByRole('alert')).toContainText('req_error');
  await retry.click();
  await expect(page.getByLabel('颜色', { exact: true })).toHaveValue('white');
  expect(uploads).toBe(1);
  expect(keys).toHaveLength(2);
  expect(keys[0]).toBeTruthy();
  expect(keys[0]).toBe(keys[1]);
  expect(polls).toBe(2);
});

test('终态失败停止轮询，显示错误；用户明确重试时才创建新任务', async ({ page }) => {
  const keys: string[] = [];
  let uploads = 0,
    polls = 0;
  await stub(page, (key, route) => {
    if (key === 'POST images') uploads++;
    if (key === 'POST garments:analyze') keys.push(route.request().headers()['idempotency-key']);
    if (key === 'GET jobs/job_01') {
      polls++;
      if (keys.length === 1)
        return ok(
          route,
          job('failed', { code: 'UPSTREAM_FAILED', message: '识别服务暂时不可用', retryable: true }),
        );
    }
  });
  await selectPhoto(page);
  await expect(page.getByRole('alert')).toContainText('UPSTREAM_FAILED · req_test');
  await expect(page.getByRole('button', { name: '确认入库', exact: true })).toHaveCount(0);
  await page.clock.install();
  await page.clock.fastForward(6000);
  expect(polls).toBe(1);
  await page.getByRole('button', { name: '重试识别' }).click();
  await expect(page.getByLabel('颜色', { exact: true })).toBeVisible();
  expect(uploads).toBe(1);
  expect(keys).toHaveLength(2);
  expect(keys[0]).not.toBe(keys[1]);
});

test('放弃导入停止下一次查询；非重试错误保留 request_id', async ({ page }) => {
  await page.clock.install();
  let polls = 0,
    allowed = true;
  await stub(page, (key, route) => {
    if (key === 'POST images' && !allowed) return bad(route, 422);
    if (key === 'GET jobs/job_01') polls++;
  });
  await selectPhoto(page);
  await expect(page.getByText('等待识别…')).toBeVisible();
  await page.getByRole('button', { name: '放弃本次导入' }).click();
  await page.clock.fastForward(6000);
  expect(polls).toBe(0);
  allowed = false;
  await selectPhoto(page);
  await expect(page.getByRole('alert')).toContainText('req_error');
  await expect(page.getByRole('button', { name: '重试识别' })).toHaveCount(0);
});

test('确认响应丢失：核对已保存记录而非重复 POST', async ({ page }) => {
  let posts = 0;
  const garments: object[] = [];
  await stub(page, (key, route) => {
    if (key === 'GET garments') return ok(route, { items: garments });
    if (key === 'POST garments:analyze') return ok(route, job('succeeded'), 202);
    if (key === 'POST garments') {
      posts++;
      garments.push({ ...image, garment_id: 'g_ack', tags: route.request().postDataJSON().tags });
      return route.abort();
    }
  });
  await selectPhoto(page);
  await page.getByLabel('颜色', { exact: true }).fill('米灰');
  await page.getByRole('button', { name: '确认入库', exact: true }).click();
  await expect(page.getByRole('status')).toContainText('先核对结果');
  await page.getByRole('button', { name: '核对入库结果' }).click();
  await expect(page.getByRole('heading', { name: '米灰 · 上衣' })).toBeVisible();
  expect(posts).toBe(1);
});

test('读取失败不伪装为空衣橱，刷新后恢复', async ({ page }) => {
  let online = false;
  await stub(page, (key, route) => (key === 'GET garments' && !online ? bad(route, 401) : undefined));
  await expect(page.getByRole('alert')).toContainText('req_error');
  await expect(page.getByText('衣架还是空的')).toHaveCount(0);
  online = true;
  await page.getByRole('button', { name: '刷新' }).click();
  await expect(page.getByText('衣架还是空的')).toBeVisible();
});

test('校验失败保留编辑，成功时包含改后的可选标签', async ({ page }) => {
  const posts: { tags: typeof tags }[] = [];
  await stub(page, (key, route) => {
    if (key === 'POST garments:analyze') return ok(route, job('succeeded'), 202);
    if (key === 'POST garments') {
      const body = route.request().postDataJSON();
      posts.push(body);
      return posts.length === 1
        ? bad(route, 422)
        : ok(route, { ...image, garment_id: 'g_edited', tags: body.tags }, 201);
    }
    if (key === 'GET garments' && posts.length > 1)
      return ok(route, { items: [{ ...image, garment_id: 'g_edited', tags: posts[1].tags }] });
  });
  await selectPhoto(page);
  const color = page.getByLabel('颜色', { exact: true });
  await color.fill('   ');
  await page.getByRole('button', { name: '确认入库', exact: true }).click();
  expect(posts).toHaveLength(0);
  await color.fill('浅蓝');
  await page.getByText('更多标签（选填）').click();
  await page.getByLabel('图案').fill('条纹');
  await page.getByLabel('厚薄').selectOption('warm');
  await page.getByLabel('风格标签').fill('  通勤，极简、通勤 ');
  await page.getByRole('button', { name: '确认入库', exact: true }).click();
  await expect(page.getByRole('alert')).toContainText('req_error');
  await expect(page.getByLabel('图案')).toHaveValue('条纹');
  await expect(color).toHaveValue('浅蓝');
  await page.getByRole('button', { name: '确认入库', exact: true }).click();
  await expect(page.getByRole('heading', { name: '浅蓝 · 上衣' })).toBeVisible();
  expect(posts[1].tags).toEqual({
    ...tags,
    color: '浅蓝',
    pattern: '条纹',
    warmth: 'warm',
    style_tags: ['通勤', '极简'],
  });
});

test('别的图片的识别结果不可确认', async ({ page }) => {
  await stub(page, (key, route) =>
    key === 'POST garments:analyze'
      ? ok(route, { ...job('succeeded'), result: { image_id: 'other', tags } }, 202)
      : undefined,
  );
  await selectPhoto(page);
  await expect(page.getByRole('alert')).toContainText('INVALID_RESULT · req_test');
  await expect(page.getByRole('button', { name: '确认入库', exact: true })).toHaveCount(0);
});
