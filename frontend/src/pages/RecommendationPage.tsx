import { useEffect, useRef, useState } from 'react';
import { ApiError, asError, pollJob, resultAs, validatePhoto, wardrobe } from '../wardrobe';
import type { Garment, Outfit, Recommendation, RecommendationRequest } from '../wardrobe';
import { FeatureError, OutfitCard, Warnings } from '../components/FeaturePrimitives';
import styles from '../styles/features.module.css';

const scenes = { commute: '通勤', casual: '休闲', business: '商务' } as const;

export function RecommendationPage({
  garments,
  onOutfits,
  initial,
}: {
  garments: Garment[];
  onOutfits: (outfits: Outfit[]) => void;
  initial?: Record<string, unknown>;
}) {
  const initialScene =
    initial?.scene === 'commute' || initial?.scene === 'casual' || initial?.scene === 'business'
      ? initial.scene
      : 'casual';
  const initialDate =
    typeof initial?.date === 'string' ? initial.date : new Date().toISOString().slice(0, 10);
  const initialCity = typeof initial?.city === 'string' ? initial.city : '上海';
  const initialRequest = typeof initial?.request === 'string' ? initial.request : '';
  const initialReferenceId =
    typeof initial?.reference_image_id === 'string' ? initial.reference_image_id : null;
  const [form, setForm] = useState<RecommendationRequest>({
    city: initialCity,
    date: initialDate,
    scene: initialScene,
    request: initialRequest,
  });
  const [reference, setReference] = useState<File | null>(null);
  const [result, setResult] = useState<Recommendation | null>(null);
  const [message, setMessage] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<ApiError | null>(null);
  const key = useRef(crypto.randomUUID());
  const jobId = useRef<string | null>(null);
  const referenceImageId = useRef<string | null>(initialReferenceId);
  const action = useRef<AbortController | null>(null);
  useEffect(() => () => action.current?.abort(), []);
  async function submit() {
    action.current?.abort();
    const ctrl = new AbortController();
    action.current = ctrl;
    setError(null);
    setResult(null);
    setMessage('正在准备推荐…');
    setBusy(true);
    try {
      let referenceId = referenceImageId.current;
      if (reference && !referenceId) {
        referenceId = (await wardrobe.upload(reference, ctrl.signal)).data.image_id;
        referenceImageId.current = referenceId;
      }
      const reply = jobId.current
        ? await wardrobe.job(jobId.current, ctrl.signal)
        : await wardrobe.recommendations(
            { ...form, reference_image_id: referenceId },
            key.current,
            ctrl.signal,
          );
      jobId.current = reply.data.job_id;
      setMessage('正在生成搭配…');
      if (reply.data.status === 'failed') {
        const jobError = reply.data.error;
        throw new ApiError(
          jobError?.message ?? '推荐任务失败。',
          jobError?.code ?? 'TASK_FAILED',
          jobError?.retryable ?? false,
          reply.request_id,
        );
      }
      const complete =
        reply.data.status === 'succeeded'
          ? { job: reply.data, requestId: reply.request_id }
          : await pollJob(reply.data.job_id, ctrl.signal, (job) => setMessage(job.stage || '正在生成搭配…'));
      const raw = resultAs<Recommendation>(complete.job);
      const recommendation = raw?.outfits
        ? raw
        : raw?.recommendation_id
          ? (await wardrobe.recommendation(raw.recommendation_id, ctrl.signal)).data
          : null;
      if (!recommendation)
        throw new ApiError('服务返回的推荐结果格式不正确。', 'INVALID_RESULT', false, complete.requestId);
      setResult(recommendation);
      onOutfits(recommendation.outfits);
      setMessage('推荐已完成');
      jobId.current = null;
      key.current = crypto.randomUUID();
    } catch (cause) {
      if (!ctrl.signal.aborted) {
        const value = asError(cause);
        setError(value);
        setMessage('');
        jobId.current = null;
        key.current = crypto.randomUUID();
      }
    } finally {
      if (!ctrl.signal.aborted) setBusy(false);
    }
  }
  return (
    <section className="panel" aria-labelledby="recommend-title">
      <header className="panel-header">
        <div>
          <p className="eyebrow">RECOMMENDATION / 推荐</p>
          <h2 id="recommend-title">按今天的场景搭一套</h2>
        </div>
      </header>
      <div className={styles.formGrid}>
        <label className={styles.field}>
          城市
          <input value={form.city} onChange={(e) => setForm({ ...form, city: e.target.value })} required />
        </label>
        <label className={styles.field}>
          日期
          <input
            type="date"
            value={form.date}
            onChange={(e) => setForm({ ...form, date: e.target.value })}
            required
          />
        </label>
        <label className={styles.field}>
          场景
          <select
            value={form.scene}
            onChange={(e) => setForm({ ...form, scene: e.target.value as RecommendationRequest['scene'] })}
          >
            {Object.entries(scenes).map(([value, label]) => (
              <option key={value} value={value}>
                {label}
              </option>
            ))}
          </select>
        </label>
      </div>
      <label className={`${styles.field} ${styles.fieldSpaced}`}>
        补充描述
        <textarea
          value={form.request ?? ''}
          onChange={(e) => setForm({ ...form, request: e.target.value })}
          placeholder="例如：想要轻便、适合步行"
        />
      </label>
      <label className={styles.field}>
        参考图（可选）
        <input
          type="file"
          accept="image/jpeg,image/png"
          onChange={(e) => {
            const file = e.target.files?.[0] ?? null;
            setReference(file && !validatePhoto(file) ? file : null);
            referenceImageId.current = null;
            jobId.current = null;
            key.current = crypto.randomUUID();
          }}
        />
      </label>
      <div className={styles.actions}>
        <button
          className="btn primary"
          type="button"
          disabled={!form.city || !form.date || busy}
          onClick={() => void submit()}
        >
          {message || '生成推荐'}
        </button>
      </div>
      {error && <FeatureError error={error} />}
      {result && (
        <>
          <Warnings warnings={result.warnings} />
          <div className={styles.resultGrid}>
            {result.outfits.map((outfit) => (
              <OutfitCard key={outfit.outfit_id} outfit={outfit} garments={garments} />
            ))}
          </div>
        </>
      )}
    </section>
  );
}
