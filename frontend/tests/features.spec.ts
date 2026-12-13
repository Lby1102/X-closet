import { expect, test } from '@playwright/test';
import { image, ok, sample, stub } from './fixtures';

const garment = {
  ...image,
  garment_id: 'g_top',
  tags: { category: 'top', color: 'navy', style_tags: ['通勤'] },
};
const outfit = { outfit_id: 'outfit_saved', garment_ids: [garment.garment_id], reason: '适合当前天气' };
const successfulJob = (type: string, result: object, warnings: string[] = []) => ({
  job_id: 'job_new',
  type,
  status: 'succeeded',
  stage: 'done',
  result,
  error: null,
  warnings,
});

test('推荐主流程发送真实契约字段、展示结果和 Mock 警告', async ({ page }) => {
  let payload: object | undefined;
  await page.route('**/healthz', (route) =>
    route.fulfill({ json: { status: 'ok', handlers: { tryon: 'mock' }, embedding: { model: 'clip-test' } } }),
  );
  await stub(page, (key, route) => {
    if (key === 'GET garments') return ok(route, { items: [garment] });
    if (key === 'POST recommendations') {
      payload = route.request().postDataJSON();
      expect(route.request().headers()['idempotency-key']).toBeTruthy();
      return ok(
        route,
        successfulJob('recommendation', {
          recommendation_id: 'rec_1',
          outfits: [outfit],
          warnings: ['推荐为契约占位实现（MOCK）'],
        }),
        202,
      );
    }
    return undefined;
  });
  await page.getByRole('button', { name: '推荐', exact: true }).click();
  await page.getByRole('button', { name: '生成推荐' }).click();
  await expect(page.getByText('outfit_saved')).toBeVisible();
  await expect(page.getByText(/契约占位实现/)).toBeVisible();
  expect(payload).toMatchObject({ city: '上海', scene: 'casual', reference_image_id: null });
  expect((payload as { date: string }).date).toMatch(/^\d{4}-\d{2}-\d{2}$/);
});

test('偏好读写及反馈 memory job 轮询使用实际字段', async ({ page }) => {
  const calls: string[] = [];
  await page.route('**/healthz', (route) => route.fulfill({ json: { status: 'ok' } }));
  await stub(page, (key, route) => {
    calls.push(key);
    if (key === 'GET preferences') return ok(route, { liked_styles: ['极简'], avoid_tags: ['荧光色'] });
    if (key === 'GET inspirations') return ok(route, { items: [] });
    if (key === 'PUT preferences') {
      expect(route.request().postDataJSON()).toEqual({
        liked_styles: ['极简', '通勤'],
        avoid_tags: ['荧光色'],
      });
      return ok(route, { liked_styles: ['极简', '通勤'], avoid_tags: ['荧光色'] });
    }
    if (key === 'POST inspirations') {
      expect(route.request().postDataJSON()).toMatchObject({
        image_id: image.image_id,
        tags: ['极简', '通勤'],
        source_url: 'https://example.test/look',
      });
      return ok(
        route,
        {
          inspiration_id: 'inspiration_1',
          ...image,
          tags: ['极简', '通勤'],
          source_url: 'https://example.test/look',
        },
        201,
      );
    }
    if (key === 'POST inspirations:collect') {
      expect(route.request().postDataJSON()).toEqual({ style: '极简通勤', season: 'winter' });
      expect(route.request().headers()['idempotency-key']).toBeTruthy();
      return ok(
        route,
        successfulJob('inspiration_collection', { added_count: 2 }, ['TREND_SOURCE_FAILED: demo']),
        202,
      );
    }
    if (key === 'GET jobs/job_new')
      return ok(
        route,
        successfulJob('inspiration_collection', { added_count: 2 }, ['TREND_SOURCE_FAILED: demo']),
      );
    if (key === 'POST recommendations')
      return ok(
        route,
        successfulJob('recommendation', {
          recommendation_id: 'rec_feedback',
          outfits: [outfit],
          warnings: [],
        }),
        202,
      );
    if (key === 'POST feedback') {
      expect(route.request().postDataJSON()).toEqual({ outfit_id: outfit.outfit_id, action: 'like' });
      return ok(route, { feedback_id: 'feedback_1', memory_job_id: 'memory_1' }, 201);
    }
    if (key === 'GET jobs/memory_1')
      return ok(
        route,
        successfulJob('memory_update', { profile_version: 3 }, ['偏好记忆为契约占位实现（MOCK）']),
      );
    return undefined;
  });
  await page.getByRole('button', { name: '偏好', exact: true }).click();
  await expect(page.getByLabel('喜欢的风格')).toHaveValue('极简');
  await page.getByLabel('喜欢的风格').fill('极简，通勤');
  await page.getByRole('button', { name: '保存偏好' }).click();
  await expect(page.getByRole('status')).toContainText('偏好已保存');
  await page.getByLabel('参考图').setInputFiles(sample);
  await page.getByLabel('图片标签').fill('极简，通勤');
  await page.getByLabel('来源链接（可选）').fill('https://example.test/look');
  await page.getByRole('button', { name: '保存喜好图' }).click();
  await expect(page.getByRole('status')).toContainText('喜好图已保存');
  await page.getByLabel('采集风格').fill('极简通勤');
  await page.getByRole('button', { name: '开始采集' }).click();
  await expect(page.getByRole('status')).toContainText('新增 2 张喜好图');
  await expect(page.getByText('TREND_SOURCE_FAILED: demo')).toBeVisible();
  await page.getByRole('button', { name: '推荐', exact: true }).click();
  await page.getByRole('button', { name: '生成推荐' }).click();
  await expect(page.getByText('outfit_saved')).toBeVisible();
  await page.getByRole('button', { name: '反馈', exact: true }).click();
  await page.getByRole('button', { name: '喜欢', exact: true }).click();
  await expect(page.getByRole('status')).toContainText('反馈已保存');
  expect(calls).toContain('PUT preferences');
});

test('路由返回澄清问题，规划校验日期数组和打包上限', async ({ page }) => {
  let planBody: { city: string; max_items: number; days: { date: string; scene: string }[] } = {
    city: '',
    max_items: 0,
    days: [],
  };
  await page.route('**/healthz', (route) => route.fulfill({ json: { status: 'ok' } }));
  await stub(page, (key, route) => {
    if (key === 'POST assistant/route')
      return ok(route, {
        action: 'clarify',
        arguments: {},
        missing_fields: ['date'],
        question: '请问是哪一天？',
      });
    if (key === 'POST plans') {
      planBody = route.request().postDataJSON();
      return ok(
        route,
        successfulJob('plan', {
          plan_id: 'plan_1',
          days: [{ date: planBody.days[0].date, outfit }],
          packing_garment_ids: [garment.garment_id],
        }),
        202,
      );
    }
    return undefined;
  });
  await page.getByRole('button', { name: '路由入口' }).click();
  await page.getByLabel('需求').fill('帮我搭配');
  await page.getByRole('button', { name: '识别需求' }).click();
  await expect(page.getByText('请问是哪一天？')).toBeVisible();
  await page.getByRole('button', { name: '多日规划' }).click();
  await page.getByRole('button', { name: '生成规划' }).click();
  await expect(page.getByText(/打包清单/)).toBeVisible();
  expect(planBody).toMatchObject({ city: '上海', max_items: 5, days: [{ scene: 'commute' }] });
});

test('试穿先上传本人照片并发送搭配、单品字段，图片失败时有可读 fallback', async ({ page }) => {
  const calls: string[] = [];
  await page.route('**/healthz', (route) =>
    route.fulfill({ json: { status: 'ok', handlers: { tryon: 'mock' } } }),
  );
  await stub(page, (key, route) => {
    calls.push(key);
    if (key === 'GET garments') return ok(route, { items: [garment] });
    if (key === 'POST recommendations')
      return ok(
        route,
        successfulJob('recommendation', { recommendation_id: 'rec_tryon', outfits: [outfit], warnings: [] }),
        202,
      );
    if (key === 'POST tryons') {
      expect(route.request().postDataJSON()).toEqual({
        person_image_id: image.image_id,
        outfit_id: outfit.outfit_id,
        garment_id: garment.garment_id,
      });
      return ok(
        route,
        successfulJob(
          'tryon',
          { tryon_id: 'tryon_1', image_id: image.image_id, image_url: '/missing-tryon.jpg' },
          ['试穿为契约占位实现（MOCK）'],
        ),
        202,
      );
    }
    return undefined;
  });
  await page.getByRole('button', { name: '推荐', exact: true }).click();
  await page.getByRole('button', { name: '生成推荐' }).click();
  await expect(page.getByText('outfit_saved')).toBeVisible();
  await page.getByRole('button', { name: '试穿', exact: true }).click();
  await page.locator('input[type="file"]').setInputFiles(sample);
  await expect(
    page.getByRole('combobox', { name: '已保存搭配' }).locator('option[value="outfit_saved"]'),
  ).toHaveCount(1);
  await page.getByRole('combobox', { name: '已保存搭配' }).selectOption('outfit_saved');
  await page.getByRole('combobox', { name: '试穿单品' }).selectOption(garment.garment_id);
  await page.getByRole('button', { name: '开始试穿' }).click();
  await expect(page.getByRole('img', { name: '试穿结果图片缺失' })).toBeVisible();
  expect(calls).toContain('POST images');
  expect(calls).toContain('POST tryons');
});
