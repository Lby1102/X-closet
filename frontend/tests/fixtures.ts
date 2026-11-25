import type { Page, Route } from '@playwright/test';
import type { Tags } from '../src/wardrobe';

export const tags: Tags = {
  category: 'top',
  color: 'white',
  pattern: 'solid',
  fit: 'regular',
  warmth: 'light',
  style_tags: ['casual'],
};
export const image = { image_id: 'img_test', image_url: '/media/sample.png' };
export const sample = {
  name: 'sample.png',
  mimeType: 'image/png',
  buffer: Buffer.from(
    'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+a3ZkAAAAASUVORK5CYII=',
    'base64',
  ),
};
export const job = (status: string, error: object | null = null) => ({
  job_id: 'job_01',
  type: 'garment_analysis',
  status,
  stage: status,
  result: status === 'succeeded' ? { image_id: image.image_id, tags } : null,
  error,
  warnings: [],
});
export const ok = (route: Route, data: unknown, status = 200, headers?: Record<string, string>) =>
  route.fulfill({ status, headers, json: { data, request_id: 'req_test' } });
export const bad = (route: Route, status = 503) =>
  route.fulfill({
    status,
    json: {
      error: { code: 'TEST_ERROR', message: '服务未就绪', retryable: status >= 500 },
      request_id: 'req_error',
    },
  });
export function pathOf(route: Route) {
  return `${route.request().method()} ${new URL(route.request().url()).pathname.slice('/api/v1/'.length)}`;
}
export async function stub(page: Page, handler?: (key: string, route: Route) => Promise<void> | undefined) {
  await page.route('**/api/v1/**', async (route) => {
    const key = pathOf(route);
    const handled = handler?.(key, route);
    if (handled) return handled;
    switch (key) {
      case 'GET garments':
        return ok(route, { items: [] });
      case 'POST images':
        return ok(route, image, 201);
      case 'POST garments:analyze':
        return ok(route, job('queued'), 202);
      case 'GET jobs/job_01':
        return ok(route, job('succeeded'));
      default:
        return route.fulfill({ status: 405, body: `Unexpected ${key}` });
    }
  });
  await page.goto('/');
}
export const selectPhoto = (page: Page) => page.locator('input[type=file]').setInputFiles(sample);
