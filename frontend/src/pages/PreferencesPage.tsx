import { useEffect, useRef, useState } from 'react';
import { ApiError, asError, pollJob, resultAs, validatePhoto, wardrobe } from '../wardrobe';
import type {
  ApiError as ApiErrorType,
  CollectInspirationsRequest,
  Inspiration,
  Preferences,
} from '../wardrobe';
import { FeatureError, FallbackImage, Warnings } from '../components/FeaturePrimitives';
import styles from '../styles/features.module.css';

export function PreferencesPage() {
  const [preferences, setPreferences] = useState<Preferences>({ liked_styles: [], avoid_tags: [] });
  const [liked, setLiked] = useState('');
  const [avoid, setAvoid] = useState('');
  const [inspirations, setInspirations] = useState<Inspiration[]>([]);
  const [inspirationFile, setInspirationFile] = useState<File | null>(null);
  const [inspirationTags, setInspirationTags] = useState('');
  const [sourceUrl, setSourceUrl] = useState('');
  const [collectStyle, setCollectStyle] = useState('');
  const [season, setSeason] = useState<CollectInspirationsRequest['season']>('winter');
  const [message, setMessage] = useState('');
  const [collectWarnings, setCollectWarnings] = useState<string[]>([]);
  const [error, setError] = useState<ApiErrorType | null>(null);
  const action = useRef<AbortController | null>(null);
  const inspirationLock = useRef(false);
  const collectKey = useRef(crypto.randomUUID());

  useEffect(() => {
    const ctrl = new AbortController();
    action.current = ctrl;
    void Promise.all([wardrobe.preferences(ctrl.signal), wardrobe.inspirations(ctrl.signal)])
      .then(([preferenceReply, inspirationReply]) => {
        if (ctrl.signal.aborted) return;
        setPreferences(preferenceReply.data);
        setLiked(preferenceReply.data.liked_styles.join('，'));
        setAvoid(preferenceReply.data.avoid_tags.join('，'));
        setInspirations(inspirationReply.data.items);
      })
      .catch((cause) => {
        if (!ctrl.signal.aborted) setError(asError(cause));
      });
    return () => ctrl.abort();
  }, []);

  function splitTags(value: string) {
    return value
      .split(/[,，、]/)
      .map((item) => item.trim())
      .filter(Boolean);
  }

  async function save() {
    action.current?.abort();
    const ctrl = new AbortController();
    action.current = ctrl;
    setError(null);
    setMessage('正在保存…');
    try {
      const reply = await wardrobe.updatePreferences(
        { liked_styles: splitTags(liked), avoid_tags: splitTags(avoid) },
        ctrl.signal,
      );
      if (!ctrl.signal.aborted) {
        setPreferences(reply.data);
        setMessage('偏好已保存');
      }
    } catch (cause) {
      if (!ctrl.signal.aborted) setError(asError(cause));
    }
  }

  async function addInspiration() {
    if (!inspirationFile || inspirationLock.current) return;
    const validation = validatePhoto(inspirationFile);
    if (validation) {
      setError(new ApiError(validation, 'INVALID_FILE', false));
      return;
    }
    inspirationLock.current = true;
    const ctrl = new AbortController();
    action.current = ctrl;
    setError(null);
    setMessage('正在保存喜好图…');
    try {
      const image = await wardrobe.upload(inspirationFile, ctrl.signal);
      const reply = await wardrobe.createInspiration(
        {
          image_id: image.data.image_id,
          tags: splitTags(inspirationTags),
          source_url: sourceUrl.trim() || null,
        },
        ctrl.signal,
      );
      if (!ctrl.signal.aborted) {
        setInspirations((old) => [
          reply.data,
          ...old.filter((item) => item.inspiration_id !== reply.data.inspiration_id),
        ]);
        setInspirationFile(null);
        setMessage('喜好图已保存');
      }
    } catch (cause) {
      if (!ctrl.signal.aborted) setError(asError(cause));
    } finally {
      inspirationLock.current = false;
    }
  }

  async function collect() {
    const style = collectStyle.trim();
    if (!style) return;
    const ctrl = new AbortController();
    action.current = ctrl;
    setError(null);
    setMessage('正在采集喜好图…');
    try {
      const reply = await wardrobe.collectInspirations({ style, season }, collectKey.current, ctrl.signal);
      const final =
        reply.data.status === 'succeeded' || reply.data.status === 'failed'
          ? { job: reply.data, requestId: reply.request_id }
          : await pollJob(reply.data.job_id, ctrl.signal, (job) =>
              setMessage(job.stage || '正在采集喜好图…'),
            );
      const data = resultAs<{ added_count: number }>(final.job);
      if (!ctrl.signal.aborted) {
        setMessage(`采集完成，新增 ${data?.added_count ?? 0} 张喜好图`);
        setCollectWarnings(final.job.warnings ?? []);
        collectKey.current = crypto.randomUUID();
        const list = await wardrobe.inspirations(ctrl.signal);
        if (!ctrl.signal.aborted) setInspirations(list.data.items);
      }
    } catch (cause) {
      if (!ctrl.signal.aborted) setError(asError(cause));
    }
  }

  return (
    <section className="panel" aria-labelledby="preferences-title">
      <header className="panel-header">
        <div>
          <p className="eyebrow">偏好</p>
          <h2 id="preferences-title">告诉推荐器你的取舍</h2>
        </div>
      </header>
      <p className={styles.muted}>喜欢什么、避开什么。中英文写法都认：「简约」和「minimal」算同一个风格。</p>
      <div className={styles.formGrid}>
        <label className={styles.field}>
          喜欢的风格
          <input
            value={liked}
            onChange={(e) => setLiked(e.target.value)}
            placeholder="通勤，极简 / minimal"
          />
        </label>
        <label className={styles.field}>
          想避开的标签
          <input value={avoid} onChange={(e) => setAvoid(e.target.value)} placeholder="荧光色，紧身 / neon" />
        </label>
      </div>
      <div className={styles.actions}>
        <button
          className="btn primary"
          type="button"
          onClick={() => void save()}
          disabled={message === '正在保存…'}
        >
          保存偏好
        </button>
      </div>
      <section className={styles.subsection} aria-labelledby="inspiration-title">
        <h3 id="inspiration-title">喜好图</h3>
        <p className={styles.muted}>保存一张参考图，或按风格采集趋势案例。</p>
        <div className={styles.formGrid}>
          <label className={styles.field}>
            参考图
            <input
              type="file"
              accept="image/jpeg,image/png"
              onChange={(e) => setInspirationFile(e.target.files?.[0] ?? null)}
            />
          </label>
          <label className={styles.field}>
            图片标签
            <input
              value={inspirationTags}
              onChange={(e) => setInspirationTags(e.target.value)}
              placeholder="极简，通勤"
            />
          </label>
          <label className={styles.field}>
            来源链接（可选）
            <input value={sourceUrl} onChange={(e) => setSourceUrl(e.target.value)} />
          </label>
        </div>
        <div className={styles.actions}>
          <button
            className="btn secondary"
            type="button"
            disabled={!inspirationFile || message === '正在保存喜好图…'}
            onClick={() => void addInspiration()}
          >
            保存喜好图
          </button>
        </div>
        <div className={styles.formGrid}>
          <label className={styles.field}>
            采集风格
            <input
              value={collectStyle}
              onChange={(e) => setCollectStyle(e.target.value)}
              placeholder="极简通勤"
            />
          </label>
          <label className={styles.field}>
            季节
            <select
              value={season ?? ''}
              onChange={(e) => setSeason((e.target.value || null) as CollectInspirationsRequest['season'])}
            >
              <option value="spring">春季</option>
              <option value="summer">夏季</option>
              <option value="autumn">秋季</option>
              <option value="winter">冬季</option>
              <option value="">不限</option>
            </select>
          </label>
        </div>
        <div className={styles.actions}>
          <button
            className="btn secondary"
            type="button"
            disabled={!collectStyle.trim() || message === '正在采集喜好图…'}
            onClick={() => void collect()}
          >
            开始采集
          </button>
        </div>
        {inspirations.length > 0 && (
          <div className={styles.inspirationGrid}>
            {inspirations.map((item) => (
              <article className={styles.outfitCard} key={item.inspiration_id}>
                <FallbackImage src={item.image_url} alt="喜好图" />
                <p className={styles.muted}>
                  {item.tags.join('、') || '未标记'}
                  {item.source_url ? ` · ${item.source_url}` : ''}
                </p>
              </article>
            ))}
          </div>
        )}
      </section>
      {message && (
        <p className={styles.notice} role="status">
          {message}
        </p>
      )}
      <Warnings warnings={collectWarnings} />
      {error && <FeatureError error={error} />}
      <p className={styles.muted}>
        当前已保存：{preferences.liked_styles.length} 个喜欢风格，{preferences.avoid_tags.length} 个避开标签。
      </p>
    </section>
  );
}
