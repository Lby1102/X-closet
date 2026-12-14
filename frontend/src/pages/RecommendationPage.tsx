import { useEffect, useRef, useState } from 'react';
import { ApiError, asError, pollJob, resultAs, validatePhoto, wardrobe } from '../wardrobe';
import type { Garment, Recommendation, RecommendationRequest } from '../wardrobe';
import { FeatureError, OutfitCard, Warnings } from '../components/FeaturePrimitives';
import {
  clearHistory,
  formatSavedAt,
  loadForm,
  loadHistory,
  pushHistory,
  saveForm,
  type HistoryEntry,
  type SavedRecommendation,
} from '../persistence';
import styles from '../styles/features.module.css';

const scenes = { commute: '通勤', casual: '休闲', business: '商务' } as const;

function today(): string {
  return new Date().toISOString().slice(0, 10);
}

function initialForm(initial?: Record<string, unknown>): RecommendationRequest {
  const remembered = loadForm();
  const scene = initial?.scene ?? remembered?.scene ?? 'casual';
  return {
    city: (typeof initial?.city === 'string' ? initial.city : null) ?? remembered?.city ?? '上海',
    date: (typeof initial?.date === 'string' ? initial.date : null) ?? remembered?.date ?? today(),
    scene: scene === 'commute' || scene === 'casual' || scene === 'business' ? scene : 'casual',
    request: (typeof initial?.request === 'string' ? initial.request : null) ?? remembered?.request ?? '',
  };
}

export function RecommendationPage({
  garments,
  saved,
  onSaved,
  initial,
}: {
  garments: Garment[];
  saved: SavedRecommendation | null;
  onSaved: (next: Recommendation | null, form?: RecommendationRequest | null) => void;
  initial?: Record<string, unknown>;
}) {
  const [form, setForm] = useState<RecommendationRequest>(() => initialForm(initial));
  const [history, setHistory] = useState<HistoryEntry[]>(() => loadHistory());
  const [message, setMessage] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<ApiError | null>(null);
  const key = useRef(crypto.randomUUID());
  const jobId = useRef<string | null>(null);
  const referenceImageId = useRef<string | null>(
    typeof initial?.reference_image_id === 'string' ? initial.reference_image_id : null,
  );
  const reference = useRef<File | null>(null);
  const [referenceName, setReferenceName] = useState<string>('');
  const action = useRef<AbortController | null>(null);
  useEffect(() => () => action.current?.abort(), []);

  // 表单改动即落盘：刷新页面后还能接着改，不必重新填城市和日期。
  useEffect(() => {
    saveForm(form);
  }, [form]);

  function update(patch: Partial<RecommendationRequest>) {
    setForm((old) => ({ ...old, ...patch }));
    // 换了输入，上一次的任务缓存就作废，重新提交必须用新的幂等键。
    jobId.current = null;
    key.current = crypto.randomUUID();
  }

  async function submit() {
    action.current?.abort();
    const ctrl = new AbortController();
    action.current = ctrl;
    setError(null);
    setMessage('正在准备推荐…');
    setBusy(true);
    try {
      let referenceId = referenceImageId.current;
      if (reference.current && !referenceId) {
        referenceId = (await wardrobe.upload(reference.current, ctrl.signal)).data.image_id;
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
          jobError?.message ?? '推荐任务失败，请稍后重试。',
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
        throw new ApiError(
          '没能读到这次的推荐结果，请再试一次。',
          'INVALID_RESULT',
          false,
          complete.requestId,
        );
      onSaved(recommendation, form);
      setHistory(
        pushHistory({
          recommendationId: recommendation.recommendation_id,
          outfitCount: recommendation.outfits.length,
          city: form.city,
          date: form.date,
          scene: form.scene,
          outfits: recommendation.outfits,
          warnings: recommendation.warnings ?? [],
        }),
      );
      setMessage('推荐已完成');
      jobId.current = null;
      key.current = crypto.randomUUID();
    } catch (cause) {
      if (!ctrl.signal.aborted) {
        setError(asError(cause));
        setMessage('');
        jobId.current = null;
        key.current = crypto.randomUUID();
      }
    } finally {
      if (!ctrl.signal.aborted) setBusy(false);
    }
  }

  function reopen(entry: HistoryEntry) {
    onSaved(
      {
        recommendation_id: entry.recommendationId,
        outfits: entry.outfits,
        warnings: entry.warnings,
      },
      { city: entry.city, date: entry.date, scene: entry.scene, request: form.request ?? '' },
    );
    setForm((old) => ({ ...old, city: entry.city, date: entry.date, scene: entry.scene }));
    setMessage('');
    setError(null);
  }

  const result = saved?.recommendation ?? null;

  return (
    <section className="panel" aria-labelledby="recommend-title">
      <header className="panel-header">
        <div>
          <p className="eyebrow">推荐</p>
          <h2 id="recommend-title">按今天的场景搭一套</h2>
        </div>
        {result && (
          <button className="btn small secondary" type="button" onClick={() => onSaved(null)}>
            收起结果
          </button>
        )}
      </header>
      <div className={styles.formGrid}>
        <label className={styles.field}>
          城市
          <input
            name="city"
            value={form.city}
            onChange={(e) => update({ city: e.target.value })}
            placeholder="例如 上海"
            required
          />
        </label>
        <label className={styles.field}>
          日期
          <input
            name="date"
            type="date"
            value={form.date}
            onChange={(e) => update({ date: e.target.value })}
            required
          />
        </label>
        <label className={styles.field}>
          场景
          <select
            name="scene"
            value={form.scene}
            onChange={(e) => update({ scene: e.target.value as RecommendationRequest['scene'] })}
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
        想怎么穿（选填）
        <textarea
          value={form.request ?? ''}
          onChange={(e) => update({ request: e.target.value })}
          placeholder="例如：想轻便一点，方便走很多路"
        />
      </label>
      <label className={`${styles.field} ${styles.fieldSpaced}`}>
        参考图（选填）
        <input
          type="file"
          accept="image/jpeg,image/png"
          onChange={(e) => {
            const file = e.target.files?.[0] ?? null;
            const problem = file ? validatePhoto(file) : null;
            reference.current = file && !problem ? file : null;
            setReferenceName(file ? (problem ?? file.name) : '');
            referenceImageId.current = null;
            jobId.current = null;
            key.current = crypto.randomUUID();
          }}
        />
      </label>
      {referenceName && <p className={styles.muted}>{referenceName}</p>}
      <div className={styles.actions}>
        <button
          className="btn primary"
          type="button"
          disabled={!form.city || !form.date || busy}
          onClick={() => void submit()}
        >
          {busy ? message || '正在生成…' : '生成推荐'}
        </button>
      </div>
      {!busy && message && (
        <p className={styles.notice} role="status">
          {message}
        </p>
      )}
      {error && <FeatureError error={error} />}
      {result && (
        <>
          <Warnings warnings={result.warnings} />
          <div className={styles.resultGrid}>
            {result.outfits.map((outfit, index) => (
              <OutfitCard
                key={outfit.outfit_id}
                outfit={outfit}
                garments={garments}
                label={String.fromCharCode(65 + index)}
              />
            ))}
          </div>
        </>
      )}
      {history.length > 0 && (
        <div className={styles.history}>
          <div className={styles.historyHead}>
            <h3>最近推荐</h3>
            <button className="text-btn" type="button" onClick={() => setHistory(clearHistory())}>
              清空
            </button>
          </div>
          <ul aria-label="最近推荐">
            {history.map((entry) => (
              <li key={entry.recommendationId}>
                <button
                  type="button"
                  onClick={() => reopen(entry)}
                  title={`${entry.city} ${entry.date} ${scenes[entry.scene]}`}
                >
                  <strong>{scenes[entry.scene]}</strong>
                  <span>
                    {entry.city} · {entry.date} · {entry.outfitCount} 套
                  </span>
                  <time dateTime={entry.savedAt}>{formatSavedAt(entry.savedAt)}</time>
                </button>
              </li>
            ))}
          </ul>
        </div>
      )}
    </section>
  );
}
