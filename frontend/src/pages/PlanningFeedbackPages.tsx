import { useEffect, useRef, useState } from 'react';
import { ApiError, asError, pollJob, resultAs, wardrobe } from '../wardrobe';
import type { ApiError as ApiErrorType, Garment, Outfit } from '../wardrobe';
import { FeatureError, OutfitCard, Warnings, garmentLabel } from '../components/FeaturePrimitives';
import styles from '../styles/features.module.css';

export function FeedbackPage({ outfits, garments }: { outfits: Outfit[]; garments: Garment[] }) {
  const [message, setMessage] = useState('');
  const [error, setError] = useState<ApiErrorType | null>(null);
  const action = useRef<AbortController | null>(null);
  const key = useRef(crypto.randomUUID());
  const feedbackLock = useRef(false);
  useEffect(() => () => action.current?.abort(), []);
  async function feedback(outfit: Outfit, vote: 'like' | 'dislike') {
    if (feedbackLock.current) return;
    feedbackLock.current = true;
    const ctrl = new AbortController();
    action.current = ctrl;
    setError(null);
    setMessage('正在保存反馈…');
    try {
      const reply = await wardrobe.feedback(
        { outfit_id: outfit.outfit_id, action: vote },
        key.current,
        ctrl.signal,
      );
      const memory = await pollJob(reply.data.memory_job_id, ctrl.signal, (job) =>
        setMessage(job.stage || '正在更新偏好记忆…'),
      );
      if (!ctrl.signal.aborted) {
        const version = String(
          (memory.job.result as { profile_version?: number } | null)?.profile_version ?? '已更新',
        );
        setMessage(`反馈已保存，之后的推荐会更贴近你的口味（偏好版本 ${version}）。`);
        key.current = crypto.randomUUID();
      }
    } catch (cause) {
      if (!ctrl.signal.aborted) {
        setError(asError(cause));
        setMessage('');
      }
    } finally {
      feedbackLock.current = false;
    }
  }
  const available = outfits.length ? outfits : [];
  return (
    <section className="panel" aria-labelledby="feedback-title">
      <header className="panel-header">
        <div>
          <p className="eyebrow">反馈</p>
          <h2 id="feedback-title">让搭配越用越合心意</h2>
        </div>
      </header>
      <p className={styles.muted}>对已生成的搭配说说喜欢或不喜欢，之后的推荐会据此调整。</p>
      {available.length ? (
        <div className={styles.resultGrid}>
          {available.map((outfit, index) => (
            <OutfitCard
              key={outfit.outfit_id}
              outfit={outfit}
              garments={garments}
              label={String.fromCharCode(65 + index)}
              onFeedback={(vote) => void feedback(outfit, vote)}
            />
          ))}
        </div>
      ) : (
        <p className={styles.notice}>还没有可反馈的搭配，先去「推荐」页生成一套。</p>
      )}
      {message && (
        <p className={styles.notice} role="status">
          {message}
        </p>
      )}
      {error && <FeatureError error={error} />}
    </section>
  );
}

export function PlanningPage({
  garments,
  initial,
}: {
  garments: Garment[];
  initial?: Record<string, unknown>;
}) {
  const initialCity = typeof initial?.city === 'string' ? initial.city : '上海';
  const initialDate =
    typeof initial?.date === 'string' ? initial.date : new Date().toISOString().slice(0, 10);
  const initialScene =
    initial?.scene === 'commute' || initial?.scene === 'casual' || initial?.scene === 'business'
      ? initial.scene
      : 'commute';
  const initialMaxItems =
    typeof initial?.max_items === 'number' && initial.max_items >= 1 ? initial.max_items : 5;
  const initialDays = Array.isArray(initial?.days)
    ? initial.days.filter(
        (day): day is { date: string; scene: 'commute' | 'casual' | 'business' } =>
          typeof day === 'object' &&
          day !== null &&
          typeof day.date === 'string' &&
          (day.scene === 'commute' || day.scene === 'casual' || day.scene === 'business'),
      )
    : [];
  const [city, setCity] = useState(initialCity);
  const [days, setDays] = useState<{ date: string; scene: 'commute' | 'casual' | 'business' }[]>(
    initialDays.length ? initialDays : [{ date: initialDate, scene: initialScene }],
  );
  const [maxItems, setMaxItems] = useState(initialMaxItems);
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<{
    days: { date: string; outfit: Outfit }[];
    packing_garment_ids: string[];
    warnings?: string[];
  } | null>(null);
  const [message, setMessage] = useState('');
  const [error, setError] = useState<ApiErrorType | null>(null);
  const ctrl = useRef<AbortController | null>(null);
  const key = useRef(crypto.randomUUID());
  const jobId = useRef<string | null>(null);
  useEffect(() => () => ctrl.current?.abort(), []);
  function changeDay(index: number, value: Partial<(typeof days)[number]>) {
    setDays((old) => old.map((day, i) => (i === index ? { ...day, ...value } : day)));
  }
  async function submit() {
    ctrl.current?.abort();
    const current = new AbortController();
    ctrl.current = current;
    setMessage('正在规划…');
    setBusy(true);
    setError(null);
    try {
      const reply = jobId.current
        ? await wardrobe.job(jobId.current, current.signal)
        : await wardrobe.plan({ city, days, max_items: maxItems }, key.current, current.signal);
      jobId.current = reply.data.job_id;
      if (reply.data.status === 'failed') {
        const jobError = reply.data.error;
        throw new ApiError(
          jobError?.message ?? '规划任务失败。',
          jobError?.code ?? 'TASK_FAILED',
          jobError?.retryable ?? false,
          reply.request_id,
        );
      }
      const final =
        reply.data.status === 'succeeded'
          ? reply.data
          : (await pollJob(reply.data.job_id, current.signal, (job) => setMessage(job.stage || '正在规划…')))
              .job;
      const data = resultAs<{
        days: { date: string; outfit: Outfit }[];
        packing_garment_ids: string[];
        warnings?: string[];
      }>(final);
      if (!data?.days) throw new ApiError('规划结果格式不正确。', 'INVALID_RESULT', false);
      setResult(data);
      setMessage('规划已完成');
      jobId.current = null;
      key.current = crypto.randomUUID();
    } catch (cause) {
      if (!current.signal.aborted) {
        setError(asError(cause));
        setMessage('');
        jobId.current = null;
        key.current = crypto.randomUUID();
      }
    } finally {
      if (!current.signal.aborted) setBusy(false);
    }
  }
  const sceneLabels = { commute: '通勤', casual: '休闲', business: '商务' };
  return (
    <section className="panel" aria-labelledby="plan-title">
      <header className="panel-header">
        <div>
          <p className="eyebrow">多日规划</p>
          <h2 id="plan-title">规划接下来几天的穿搭</h2>
        </div>
      </header>
      <p className={styles.muted}>按每天的日期和场景生成搭配，并把跨日重复身穿的单品汇总成一份行李清单。</p>
      <div className={styles.formGrid}>
        <label className={styles.field}>
          城市
          <input value={city} onChange={(e) => setCity(e.target.value)} />
        </label>
        <label className={styles.field}>
          最多带几件
          <input
            type="number"
            min={1}
            value={maxItems}
            onChange={(e) => setMaxItems(Math.max(1, Number(e.target.value)))}
          />
        </label>
      </div>
      {days.map((day, index) => (
        <div className={styles.planDay} key={index}>
          <label className={styles.field}>
            第 {index + 1} 天
            <input
              type="date"
              value={day.date}
              onChange={(e) => changeDay(index, { date: e.target.value })}
            />
          </label>
          <label className={styles.field}>
            场景
            <select
              value={day.scene}
              onChange={(e) => changeDay(index, { scene: e.target.value as typeof day.scene })}
            >
              {Object.entries(sceneLabels).map(([value, label]) => (
                <option key={value} value={value}>
                  {label}
                </option>
              ))}
            </select>
          </label>
          {days.length > 1 && (
            <button
              className="btn secondary small"
              type="button"
              onClick={() => setDays((old) => old.filter((_, i) => i !== index))}
            >
              移除
            </button>
          )}
        </div>
      ))}
      <div className={styles.actions}>
        <button
          className="btn secondary"
          type="button"
          disabled={days.length >= 7}
          onClick={() =>
            setDays((old) => [
              ...old,
              {
                date: new Date(Date.now() + old.length * 86400000).toISOString().slice(0, 10),
                scene: 'commute',
              },
            ])
          }
        >
          添加日期
        </button>
        <button className="btn primary" type="button" disabled={!city || busy} onClick={() => void submit()}>
          {message || '生成规划'}
        </button>
      </div>
      {error && <FeatureError error={error} />}
      {result && (
        <>
          <Warnings warnings={result.warnings} />
          <div className={styles.resultGrid}>
            {result.days.map((day, index) => (
              <article className={styles.outfitCard} key={day.date}>
                <header className={styles.outfitHead}>
                  <span className={styles.outfitBadge}>第 {index + 1} 天</span>
                  <span className={styles.outfitCount}>{day.date}</span>
                </header>
                <OutfitCard outfit={day.outfit} garments={garments} />
              </article>
            ))}
          </div>
          <p className={styles.notice}>
            打包清单：
            {result.packing_garment_ids
              .map((id) => {
                const garment = garments.find((g) => g.garment_id === id);
                return garment ? garmentLabel(garment) : null;
              })
              .filter(Boolean)
              .join('、') || '无'}
            （共 {result.packing_garment_ids.length} 件，上限 {maxItems} 件）
          </p>
        </>
      )}
    </section>
  );
}
