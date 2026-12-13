import { useEffect, useRef, useState } from 'react';
import { ApiError, asError, pollJob, resultAs, validatePhoto, wardrobe } from '../wardrobe';
import type {
  ApiError as ApiErrorType,
  Garment,
  HealthStatus,
  Outfit,
  RouteResponse,
  TryOnResult,
} from '../wardrobe';
import { FeatureError, FallbackImage, Warnings } from '../components/FeaturePrimitives';
import styles from '../styles/features.module.css';

export function RoutingPage({
  onNavigate,
}: {
  onNavigate: (page: string, arguments_: Record<string, unknown>) => void;
}) {
  const [text, setText] = useState('');
  const [response, setResponse] = useState<RouteResponse | null>(null);
  const [error, setError] = useState<ApiErrorType | null>(null);
  const ctrl = useRef<AbortController | null>(null);
  useEffect(() => () => ctrl.current?.abort(), []);
  async function submit() {
    ctrl.current?.abort();
    const current = new AbortController();
    ctrl.current = current;
    setError(null);
    try {
      const reply = await wardrobe.route({ text }, current.signal);
      if (!current.signal.aborted) setResponse(reply.data);
    } catch (cause) {
      if (!current.signal.aborted) setError(asError(cause));
    }
  }
  const labels: Record<RouteResponse['action'], string> = {
    wardrobe: '衣橱',
    recommend: '推荐',
    tryon: '试穿',
    plan: '多日规划',
    clarify: '需要补充信息',
  };
  return (
    <section className="panel" aria-labelledby="route-title">
      <header className="panel-header">
        <div>
          <p className="eyebrow">ASSISTANT / 路由入口</p>
          <h2 id="route-title">说说你现在要做什么</h2>
        </div>
      </header>
      <label className={styles.field}>
        需求
        <textarea
          value={text}
          onChange={(e) => setText(e.target.value)}
          placeholder="例如：帮我安排明天的通勤穿搭"
        />
      </label>
      <div className={styles.actions}>
        <button className="btn primary" type="button" disabled={!text.trim()} onClick={() => void submit()}>
          识别需求
        </button>
      </div>
      {error && <FeatureError error={error} />}
      {response && (
        <div className={styles.notice}>
          <p className={styles.routeAction}>{labels[response.action]}</p>
          {response.question && <p>{response.question}</p>}
          {response.missing_fields.length > 0 && <p>还需要：{response.missing_fields.join('、')}</p>}
          {response.action !== 'clarify' && (
            <button
              className="btn secondary small"
              type="button"
              onClick={() =>
                onNavigate(
                  response.action === 'recommend'
                    ? 'recommendation'
                    : response.action === 'plan'
                      ? 'planning'
                      : response.action === 'tryon'
                        ? 'tryon'
                        : 'wardrobe',
                  response.arguments,
                )
              }
            >
              前往对应功能
            </button>
          )}
        </div>
      )}
    </section>
  );
}

export function TryOnPage({
  garments,
  outfits,
  initial,
}: {
  garments: Garment[];
  outfits: Outfit[];
  initial?: Record<string, unknown>;
}) {
  const initialOutfitId = typeof initial?.outfit_id === 'string' ? initial.outfit_id : '';
  const initialGarmentId = typeof initial?.garment_id === 'string' ? initial.garment_id : '';
  const [outfitId, setOutfitId] = useState(initialOutfitId);
  const [garmentId, setGarmentId] = useState(initialGarmentId);
  const [person, setPerson] = useState<File | null>(null);
  const [result, setResult] = useState<TryOnResult | null>(null);
  const [warnings, setWarnings] = useState<string[]>([]);
  const [error, setError] = useState<ApiErrorType | null>(null);
  const [message, setMessage] = useState('');
  const ctrl = useRef<AbortController | null>(null);
  const key = useRef(crypto.randomUUID());
  const jobId = useRef<string | null>(null);
  const personImageId = useRef<string | null>(null);
  useEffect(() => () => ctrl.current?.abort(), []);
  const selectedOutfit = outfits.find((outfit) => outfit.outfit_id === outfitId);
  const selectedGarments =
    selectedOutfit?.garment_ids
      .map((id) => garments.find((garment) => garment.garment_id === id))
      .filter((garment): garment is Garment => Boolean(garment)) ?? [];
  async function submit() {
    if (!person || !selectedOutfit || !garmentId) return;
    ctrl.current?.abort();
    const current = new AbortController();
    ctrl.current = current;
    setError(null);
    setResult(null);
    setWarnings([]);
    setMessage('正在上传人像…');
    try {
      const validation = validatePhoto(person);
      if (validation) throw new ApiError(validation, 'INVALID_FILE', false);
      const uploadedPersonImageId =
        personImageId.current ?? (await wardrobe.upload(person, current.signal)).data.image_id;
      personImageId.current = uploadedPersonImageId;
      const reply = jobId.current
        ? await wardrobe.job(jobId.current, current.signal)
        : await wardrobe.tryon(
            {
              person_image_id: uploadedPersonImageId,
              outfit_id: outfitId,
              garment_id: garmentId,
            },
            key.current,
            current.signal,
          );
      jobId.current = reply.data.job_id;
      setWarnings(reply.data.warnings ?? []);
      if (reply.data.status === 'failed') {
        const jobError = reply.data.error;
        throw new ApiError(
          jobError?.message ?? '试穿任务失败。',
          jobError?.code ?? 'TASK_FAILED',
          jobError?.retryable ?? false,
          reply.request_id,
        );
      }
      setMessage('正在生成试穿结果…');
      const final =
        reply.data.status === 'succeeded'
          ? reply.data
          : (
              await pollJob(reply.data.job_id, current.signal, (job) => {
                setWarnings(job.warnings ?? []);
                setMessage(job.stage || '正在生成试穿结果…');
              })
            ).job;
      const data = resultAs<TryOnResult>(final);
      if (!data?.image_url) throw new ApiError('试穿结果缺少图片。', 'INVALID_RESULT', false);
      setResult(data);
      setMessage('试穿已完成');
      jobId.current = null;
      key.current = crypto.randomUUID();
    } catch (cause) {
      if (!current.signal.aborted) {
        setError(asError(cause));
        setMessage('');
        jobId.current = null;
        key.current = crypto.randomUUID();
      }
    }
  }
  return (
    <section className="panel" aria-labelledby="tryon-title">
      <header className="panel-header">
        <div>
          <p className="eyebrow">TRY-ON / 试穿</p>
          <h2 id="tryon-title">用人像预览已保存搭配</h2>
        </div>
      </header>
      <div className={styles.formGrid}>
        <label className={styles.field}>
          本人照片
          <input
            type="file"
            accept="image/jpeg,image/png"
            onChange={(e) => {
              setPerson(e.target.files?.[0] ?? null);
              personImageId.current = null;
              setResult(null);
              setMessage('');
            }}
          />
        </label>
        <label className={styles.field}>
          已保存搭配
          <select
            value={outfitId}
            onChange={(e) => {
              setOutfitId(e.target.value);
              setGarmentId('');
            }}
          >
            <option value="">选择搭配</option>
            {outfits.map((outfit) => (
              <option key={outfit.outfit_id} value={outfit.outfit_id}>
                {outfit.outfit_id}
              </option>
            ))}
          </select>
        </label>
        <label className={styles.field}>
          试穿单品
          <select value={garmentId} onChange={(e) => setGarmentId(e.target.value)}>
            <option value="">选择上衣或其他单品</option>
            {selectedGarments.map((garment) => (
              <option key={garment.garment_id} value={garment.garment_id}>
                {garment.tags.color} · {garment.garment_id}
              </option>
            ))}
          </select>
        </label>
      </div>
      <div className={styles.actions}>
        <button
          className="btn primary"
          type="button"
          disabled={!person || !selectedOutfit || !garmentId || Boolean(message)}
          onClick={() => void submit()}
        >
          {message || '开始试穿'}
        </button>
      </div>
      <p className={styles.notice}>
        当前服务状态由健康信息和任务 warnings 标明。试穿 handler 可能仍为 Mock。
      </p>
      {error && <FeatureError error={error} />}
      <Warnings warnings={warnings} />
      {result && (
        <>
          <FallbackImage src={result.image_url} alt="试穿结果" />
          <Warnings warnings={warnings} />
        </>
      )}
    </section>
  );
}

export function HealthCard() {
  const [health, setHealth] = useState<HealthStatus | null>(null);
  const [error, setError] = useState<ApiErrorType | null>(null);
  useEffect(() => {
    const ctrl = new AbortController();
    void wardrobe
      .health(ctrl.signal)
      .then((reply) => {
        if (!ctrl.signal.aborted) setHealth(reply.data);
      })
      .catch((cause) => {
        if (!ctrl.signal.aborted) setError(asError(cause));
      });
    return () => ctrl.abort();
  }, []);
  if (error) return <div className={`${styles.health} ${styles.muted}`}>健康信息不可用（{error.code}）</div>;
  if (!health)
    return (
      <div className={`${styles.health} ${styles.muted}`} role="status">
        正在读取服务状态…
      </div>
    );
  const handlers = health.handlers ?? health.assembly ?? {};
  const tryon =
    Object.entries(handlers).find(([key]) => key.toLowerCase().includes('tryon'))?.[1] ?? '未报告';
  const mock = /mock/i.test(String(tryon));
  return (
    <div className={styles.health}>
      <p className={styles.eyebrow}>SERVICE / 健康信息</p>
      <p className={styles.muted}>
        状态：{String(health.status ?? '未知')} · 版本：{String(health.version ?? '未知')}
      </p>
      <p className={styles.muted}>
        模型：{String(health.embedding?.model ?? '未报告')} · 试穿：{String(tryon)}
        {mock ? '（Mock）' : ''}
      </p>
    </div>
  );
}
