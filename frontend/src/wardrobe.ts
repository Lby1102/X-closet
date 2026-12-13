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
  recommendations(payload: RecommendationRequest, key: string, signal: AbortSignal) {
    return call<Job>('/recommendations', signal, jsonPost(payload, { 'Idempotency-Key': key }));
  },
  recommendation(id: string, signal: AbortSignal) {
    return call<Recommendation>(`/recommendations/${encodeURIComponent(id)}`, signal);
  },
  preferences(signal: AbortSignal) {
    return call<Preferences>('/preferences', signal);
  },
  inspirations(signal: AbortSignal) {
    return call<{ items: Inspiration[] }>('/inspirations', signal);
  },
  createInspiration(payload: InspirationRequest, signal: AbortSignal) {
    return call<Inspiration>('/inspirations', signal, jsonPost(payload));
  },
  collectInspirations(payload: CollectInspirationsRequest, key: string, signal: AbortSignal) {
    return call<Job>('/inspirations:collect', signal, jsonPost(payload, { 'Idempotency-Key': key }));
  },
  updatePreferences(payload: Preferences, signal: AbortSignal) {
    return call<Preferences>('/preferences', signal, { ...jsonPost(payload), method: 'PUT' });
  },
  feedback(payload: FeedbackRequest, key: string, signal: AbortSignal) {
    return call<FeedbackCreated>('/feedback', signal, jsonPost(payload, { 'Idempotency-Key': key }));
  },
  plan(payload: PlanRequest, key: string, signal: AbortSignal) {
    return call<Job>('/plans', signal, jsonPost(payload, { 'Idempotency-Key': key }));
  },
  route(payload: RouteRequest, signal: AbortSignal) {
    return call<RouteResponse>('/assistant/route', signal, jsonPost(payload));
  },
  tryon(payload: TryOnRequest, key: string, signal: AbortSignal) {
    return call<Job>('/tryons', signal, jsonPost(payload, { 'Idempotency-Key': key }));
  },
  health(signal: AbortSignal) {
    return callHealth<HealthStatus>('/healthz', signal);
  },
};

export interface Outfit {
  outfit_id: string;
  garment_ids: string[];
  reason: string;
}
export interface Recommendation {
  recommendation_id: string;
  outfits: Outfit[];
  warnings: string[];
}
export interface Preferences {
  liked_styles: string[];
  avoid_tags: string[];
}
export interface Inspiration {
  inspiration_id: string;
  image_id: string;
  image_url: string;
  tags: string[];
  source_url: string | null;
}
export interface InspirationRequest {
  image_id: string;
  tags?: string[] | null;
  source_url?: string | null;
}
export interface CollectInspirationsRequest {
  style: string;
  season?: 'spring' | 'summer' | 'autumn' | 'winter' | null;
}
export interface FeedbackRequest {
  outfit_id: string;
  action: 'like' | 'dislike';
  reason?: string | null;
}
export interface FeedbackCreated {
  feedback_id: string;
  memory_job_id: string;
}
export interface RecommendationRequest {
  city: string;
  date: string;
  scene: 'commute' | 'casual' | 'business';
  request?: string | null;
  reference_image_id?: string | null;
  messages?: { role: 'user' | 'assistant'; text: string }[] | null;
}
export interface PlanRequest {
  city: string;
  days: { date: string; scene: 'commute' | 'casual' | 'business' }[];
  max_items: number;
}
export interface PlanResult {
  plan_id: string;
  days: { date: string; outfit: Outfit }[];
  packing_garment_ids: string[];
}
export interface TryOnRequest {
  person_image_id: string;
  outfit_id: string;
  garment_id: string;
}
export interface TryOnResult {
  tryon_id: string;
  image_id: string;
  image_url: string;
}
export interface RouteRequest {
  text: string;
  image_ids?: string[] | null;
  context?: {
    city?: string | null;
    date?: string | null;
    scene?: RecommendationRequest['scene'] | null;
  } | null;
}
export interface RouteResponse {
  action: 'wardrobe' | 'recommend' | 'tryon' | 'plan' | 'clarify';
  arguments: Record<string, unknown>;
  missing_fields: string[];
  question: string | null;
}
export interface HealthStatus {
  status: string;
  version?: string;
  handlers?: Record<string, string>;
  assembly?: Record<string, string>;
  embedding?: { model?: string; dimension?: number } | null;
  [key: string]: unknown;
}

async function callHealth<T>(path: string, signal: AbortSignal): Promise<ApiReply<T>> {
  const response = await fetch(path, { signal, cache: 'no-store' });
  const body = await response.json().catch(() => null);
  if (!response.ok || !body || typeof body !== 'object') {
    throw new ApiError('健康检查失败，请检查后端连接。', `HTTP_${response.status}`, response.status >= 500);
  }
  return { data: body as T, request_id: response.headers.get('X-Request-Id') ?? '', mockAdapter: false };
}

export function sleepWithAbort(ms: number, signal: AbortSignal) {
  return new Promise<void>((resolve, reject) => {
    signal.throwIfAborted();
    const timer = window.setTimeout(() => {
      signal.removeEventListener('abort', abort);
      resolve();
    }, ms);
    const abort = () => {
      window.clearTimeout(timer);
      reject(signal.reason);
    };
    signal.addEventListener('abort', abort, { once: true });
  });
}

export async function pollJob(
  id: string,
  signal: AbortSignal,
  onProgress?: (job: Job) => void,
): Promise<{ job: Job; requestId: string }> {
  let reply = await wardrobe.job(id, signal);
  while (reply.data.status === 'queued' || reply.data.status === 'running') {
    onProgress?.(reply.data);
    await sleepWithAbort(1500, signal);
    reply = await wardrobe.job(id, signal);
  }
  onProgress?.(reply.data);
  if (reply.data.status === 'failed') {
    const error = reply.data.error;
    throw new ApiError(
      error?.message ?? '任务失败。',
      error?.code ?? 'TASK_FAILED',
      error?.retryable ?? false,
      reply.request_id,
    );
  }
  return { job: reply.data, requestId: reply.request_id };
}

export function resultAs<T>(job: Job): T {
  return job.result as T;
}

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
