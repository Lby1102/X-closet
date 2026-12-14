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
import { FeatureError, FallbackImage, Warnings, garmentLabel } from '../components/FeaturePrimitives';
import styles from '../styles/features.module.css';

const actionLabels: Record<RouteResponse['action'], string> = {
  wardrobe: '入库衣物',
  recommend: '生成推荐',
  tryon: '虚拟试穿',
  plan: '多日规划',
  clarify: '还需要一点信息',
};

/** 「智能助手」：一句话说明需求，识别出动作与参数后跳到对应页面。 */
export function AssistantPage({
  onNavigate,
}: {
  onNavigate: (page: string, arguments_: Record<string, unknown>) => void;
}) {
  const [text, setText] = useState('');
  const [response, setResponse] = useState<RouteResponse | null>(null);
  const [error, setError] = useState<ApiErrorType | null>(null);
  const [copied, setCopied] = useState('');
  const ctrl = useRef<AbortController | null>(null);
  useEffect(() => () => ctrl.current?.abort(), []);
  async function submit() {
    ctrl.current?.abort();
    const current = new AbortController();
    ctrl.current = current;
    setError(null);
    setResponse(null);
    try {
      const reply = await wardrobe.route({ text }, current.signal);
      if (!current.signal.aborted) setResponse(reply.data);
    } catch (cause) {
      if (!current.signal.aborted) setError(asError(cause));
    }
  }
  const target =
    response && response.action !== 'clarify'
      ? response.action === 'recommend'
        ? 'recommendation'
        : response.action === 'plan'
          ? 'planning'
          : response.action === 'tryon'
            ? 'tryon'
            : 'wardrobe'
      : null;
  return (
    <section className="panel" aria-labelledby="assistant-title">
      <header className="panel-header">
        <div>
          <p className="eyebrow">智能助手</p>
          <h2 id="assistant-title">说说你现在要做什么</h2>
        </div>
      </header>
      <p className={styles.muted}>说出城市、日期和场景即可，例如「明天上海见客户穿什么」。</p>
      <label className={`${styles.field} ${styles.fieldSpaced}`}>
        需求
        <textarea
          value={text}
          onChange={(e) => setText(e.target.value)}
          placeholder="例如：帮我安排去杭州出差三天的通勤穿搭"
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
          <p className={styles.routeAction}>{actionLabels[response.action]}</p>
          {response.question && <p>{response.question}</p>}
          {response.missing_fields.length > 0 && (
            <p className={styles.muted}>
              还差：
              {response.missing_fields
                .map(
                  (field) =>
                    (
                      ({
                        city: '城市',
                        date: '日期',
                        scene: '场景',
                        outfit_id: '想试穿的搭配',
                        person_image_id: '你的照片',
                        garment_id: '想试穿的单品',
                        days: '每天的日期和场景',
                        max_items: '行李件数上限',
                      }) as Record<string, string>
                    )[field] ?? field,
                )
                .join('、')}
            </p>
          )}
          {target && (
            <button
              className="btn secondary small"
              type="button"
              onClick={() => {
                onNavigate(target, response.arguments);
                setCopied('已带入对应页面');
              }}
            >
              带这些条件去{actionLabels[response.action]}
            </button>
          )}
          {copied && <p className={styles.muted}>{copied}</p>}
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
    setMessage('正在上传照片…');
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
          jobError?.message ?? '试穿任务失败，请稍后重试。',
          jobError?.code ?? 'TASK_FAILED',
          jobError?.retryable ?? false,
          reply.request_id,
        );
      }
      setMessage('正在生成试穿效果…');
      const final =
        reply.data.status === 'succeeded'
          ? reply.data
          : (
              await pollJob(reply.data.job_id, current.signal, (job) => {
                setWarnings(job.warnings ?? []);
                setMessage(job.stage || '正在生成试穿效果…');
              })
            ).job;
      const data = resultAs<TryOnResult>(final);
      if (!data?.image_url)
        throw new ApiError('这次没有生成图片，请换一套搭配再试。', 'INVALID_RESULT', false);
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
          <p className="eyebrow">试穿</p>
          <h2 id="tryon-title">用人像预览已保存搭配</h2>
        </div>
      </header>
      {outfits.length === 0 && <p className={styles.notice}>还没有可试穿的搭配，先去「推荐」页生成一套。</p>}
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
            {outfits.map((outfit, index) => (
              <option key={outfit.outfit_id} value={outfit.outfit_id}>
                方案 {String.fromCharCode(65 + index)}（
                {outfit.garment_ids
                  .map((id) => {
                    const garment = garments.find((item) => item.garment_id === id);
                    return garment ? garmentLabel(garment) : null;
                  })
                  .filter(Boolean)
                  .join(' · ') || '搭配已变化'}
                ）
              </option>
            ))}
          </select>
        </label>
        <label className={styles.field}>
          试穿单品
          <select value={garmentId} onChange={(e) => setGarmentId(e.target.value)}>
            <option value="">选择单品</option>
            {selectedGarments.map((garment) => (
              <option key={garment.garment_id} value={garment.garment_id}>
                {garmentLabel(garment)}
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
      {error && <FeatureError error={error} />}
      <Warnings warnings={warnings} />
      {result && <FallbackImage src={result.image_url} alt="试穿结果" />}
    </section>
  );
}

/** 底部服务状态：用一句人话说明当前是真实模型还是演示实现。 */
export function ServiceStatus() {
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
  if (error)
    return <div className={`${styles.health} ${styles.muted}`}>暂时读不到服务状态（{error.code}）</div>;
  if (!health)
    return (
      <div className={`${styles.health} ${styles.muted}`} role="status">
        正在读取服务状态…
      </div>
    );

  const capabilities = (health.capabilities ?? {}) as Record<string, unknown>;
  const recognitionReal = capabilities.recognition === 'model';
  const recommendationReal = capabilities.recommendation === 'model';
  const tryon = String(capabilities.tryon ?? 'mock');
  const tryonReal = tryon === 'relay' || tryon === 'fashn';
  const labels = [
    recognitionReal ? '真实识别模型' : '简化识别（未接入视觉模型）',
    recommendationReal ? '真实推荐模型' : '规则推荐（未接入推荐模型）',
    tryonReal ? '真实试穿服务' : '演示试穿',
  ];
  return (
    <div className={styles.health}>
      <p className={styles.healthHead}>服务状态</p>
      <p className={styles.muted}>{labels.join(' · ')}</p>
      <p className={styles.muted}>
        <details>
          <summary>技术信息</summary>
          版本 {String(health.version ?? '未知')} · 向量模型 {String(health.embedding?.model ?? '未报告')} ·
          任务队列 {String(health.job_backend ?? '未报告')}
        </details>
      </p>
    </div>
  );
}
