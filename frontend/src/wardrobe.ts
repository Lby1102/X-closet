export const categories = {
  top: '上衣',
  bottom: '下装',
  dress: '连衣裙',
  shoes: '鞋履',
  outerwear: '外套',
} as const;
export const warmths = { light: '轻薄', medium: '适中', warm: '保暖' } as const;
export type Category = keyof typeof categories;
export interface Tags {
  category: Category;
  color: string;
  pattern?: string | null;
  fit?: string | null;
  warmth?: keyof typeof warmths | null;
  style_tags?: string[];
}
export interface ImageRef {
  image_id: string;
  image_url: string;
}
export interface Garment extends ImageRef {
  garment_id: string;
  tags: Tags;
}
export interface Problem {
  code: string;
  message: string;
  retryable: boolean;
}
interface Job {
  job_id: string;
  type: string;
  stage: string;
  status: 'queued' | 'running' | 'failed' | 'succeeded';
  result: { image_id: string; tags: Tags } | null;
  error: Problem | null;
  warnings: string[];
}
interface ApiReply<T> {
  data: T;
  request_id: string;
  mockAdapter: boolean;
}
export const userId = import.meta.env.VITE_DEMO_USER_ID?.trim() || 'u_demo';

export class ApiError extends Error {
  constructor(
    message: string,
    readonly code: string,
    readonly retryable: boolean,
    readonly requestId?: string,
    readonly status?: number,
  ) {
    super(message);
  }
}
export function asError(e: unknown) {
  return e instanceof ApiError
    ? e
    : new ApiError('暂时无法连接服务，请检查连接后重试。', 'NETWORK_ERROR', true);
}
async function call<T>(path: string, signal: AbortSignal, init: RequestInit = {}): Promise<ApiReply<T>> {
  const response = await fetch(`/api/v1${path}`, {
    ...init,
    signal,
    cache: 'no-store',
    headers: { 'X-User-Id': userId, ...init.headers },
  });
  const body = await response.json().catch(() => null);
  if (!response.ok || !body || typeof body !== 'object' || body.data == null) {
    const error: Problem | undefined = body?.error;
    throw new ApiError(
      error?.message || (response.ok ? '服务响应格式不正确。' : '服务暂不可用，请检查后端连接。'),
      error?.code || `HTTP_${response.status}`,
      error?.retryable ?? response.status >= 500,
      body?.request_id,
      response.status,
    );
  }
  return {
    data: body.data,
    request_id: body.request_id,
    mockAdapter: /^X-Closet-Mock\//i.test(response.headers.get('Server') ?? ''),
  };
}
function jsonPost(data: unknown, headers?: Record<string, string>): RequestInit {
  return {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', ...headers },
    body: JSON.stringify(data),
  };
}
export const wardrobe = {
  upload(file: File, signal: AbortSignal) {
    const form = new FormData();
    form.append('file', file);
    return call<ImageRef>('/images', signal, { method: 'POST', body: form });
  },
  analyze(imageId: string, key: string, signal: AbortSignal) {
    return call<Job>(
      '/garments:analyze',
      signal,
      jsonPost({ image_id: imageId }, { 'Idempotency-Key': key }),
    );
  },
  job(id: string, signal: AbortSignal) {
    return call<Job>(`/jobs/${encodeURIComponent(id)}`, signal);
  },
  confirm(imageId: string, tags: Tags, signal: AbortSignal) {
    return call<Garment>('/garments', signal, jsonPost({ image_id: imageId, tags }));
  },
  list(signal: AbortSignal) {
    return call<{ items: Garment[] }>('/garments', signal);
  },
};
export function validatePhoto(file: File): string | null {
  if (!(file.type ? ['image/jpeg', 'image/png'].includes(file.type) : /\.(jpe?g|png)$/i.test(file.name)))
    return '请选择 JPG 或 PNG 格式的照片。';
  if (file.size === 0) return '这张照片是空文件，请重新选择。';
  if (file.size > 10 * 1024 * 1024) return '照片超过 10 MB，请缩小后再上传。';
  return null;
}
// One analysis key per logical submission. Keep the image, key and job across transport errors.
export interface AnalysisTask {
  file: File;
  key: string;
  imageId?: string;
  jobId?: string;
}
function nextPoll(signal: AbortSignal) {
  return new Promise<void>((resolve, reject) => {
    signal.throwIfAborted();
    const abort = () => {
      clearTimeout(timer);
      reject(signal.reason);
    };
    const timer = setTimeout(() => {
      signal.removeEventListener('abort', abort);
      resolve();
    }, 2000);
    signal.addEventListener('abort', abort, { once: true });
  });
}
export async function recognize(
  task: AnalysisTask,
  signal: AbortSignal,
  progress: (message: string) => void,
) {
  if (!task.imageId) {
    progress('正在上传照片…');
    task.imageId = (await wardrobe.upload(task.file, signal)).data.image_id;
  }
  progress('正在识别衣物…');
  let reply = task.jobId
    ? await wardrobe.job(task.jobId, signal)
    : await wardrobe.analyze(task.imageId, task.key, signal);
  task.jobId = reply.data.job_id;
  while (reply.data.status === 'queued' || reply.data.status === 'running') {
    progress(reply.data.status === 'queued' ? '等待识别…' : '正在识别衣物…');
    await nextPoll(signal);
    reply = await wardrobe.job(task.jobId, signal);
  }
  if (reply.data.status === 'failed') {
    const err = reply.data.error;
    // A terminal job is immutable. A deliberate retry must submit a fresh job, not poll the failed one.
    task.jobId = undefined;
    task.key = crypto.randomUUID();
    throw new ApiError(
      err?.message || '衣物识别失败。',
      err?.code || 'ANALYSIS_FAILED',
      err?.retryable ?? false,
      reply.request_id,
    );
  }
  const result = reply.data.result;
  if (
    reply.data.status !== 'succeeded' ||
    result?.image_id !== task.imageId ||
    !result?.tags ||
    !Object.hasOwn(categories, result.tags.category) ||
    !result.tags.color?.trim()
  ) {
    throw new ApiError(
      '识别结果与当前衣物不匹配，或缺少必要标签。',
      'INVALID_RESULT',
      false,
      reply.request_id,
    );
  }
  // PR #1 has no provenance field in Tags. Its standalone adapter identifies itself in HTTP;
  // deployments that strip this header or replace its analyzer can declare the mode explicitly.
  const mode = import.meta.env.VITE_VISION_MODE;
  const mockVision = mode === 'mock' || (mode !== 'backend' && reply.mockAdapter);
  return { imageId: task.imageId, tags: result.tags, mockVision };
}
