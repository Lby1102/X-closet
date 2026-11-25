import { useEffect, useRef, useState } from 'react';
import type { FormEvent } from 'react';
import { ApiError, asError, categories, recognize, validatePhoto, wardrobe, warmths } from './wardrobe';
import type { AnalysisTask, Category, Garment, Tags } from './wardrobe';
import { Icon, Photo, SamplePrint } from './Visuals';

type Flow =
  | { kind: 'idle' }
  | { kind: 'working'; task: AnalysisTask; message: string }
  | { kind: 'failed'; task: AnalysisTask; error: ApiError }
  | { kind: 'review'; file: File; imageId: string; tags: Tags };

export function ErrorBox({ error }: { error: ApiError }) {
  return (
    <div className="notice error" role="alert">
      <strong>{error.message}</strong>
      <small>
        {error.code}
        {error.requestId && ` · ${error.requestId}`}
      </small>
    </div>
  );
}
function TagForm({
  tags,
  busy,
  uncertain,
  onConfirm,
}: {
  tags: Tags;
  busy: boolean;
  uncertain: boolean;
  onConfirm: (tags: Tags) => void;
}) {
  function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if (uncertain) {
      onConfirm(tags);
      return;
    }
    const fields = new FormData(e.currentTarget);
    const read = (name: string) => String(fields.get(name) ?? '').trim();
    const color = e.currentTarget.elements.namedItem('color') as HTMLInputElement;
    if (!read('color')) {
      color.setCustomValidity('请填写衣物颜色。');
      color.reportValidity();
      return;
    }
    const styleTags = [
      ...new Set(
        read('style')
          .split(/[,，、]/)
          .map((v) => v.trim())
          .filter(Boolean),
      ),
    ];
    const style = e.currentTarget.elements.namedItem('style') as HTMLInputElement;
    if (styleTags.length > 32 || styleTags.some((v) => v.length > 40)) {
      const details = style.closest('details');
      if (details) details.open = true;
      style.setCustomValidity('最多 32 个风格标签，每个不超过 40 字。');
      style.reportValidity();
      return;
    }
    onConfirm({
      category: read('category') as Category,
      color: read('color'),
      pattern: read('pattern') || null,
      fit: read('fit') || null,
      warmth: (read('warmth') || null) as Tags['warmth'],
      style_tags: styleTags,
    });
  }
  return (
    <form onSubmit={submit}>
      <fieldset disabled={busy || uncertain} className="editor">
        <legend>核对识别标签</legend>
        <div className="field-pair">
          <label>
            类别
            <select name="category" defaultValue={tags.category}>
              {Object.entries(categories).map(([v, label]) => (
                <option value={v} key={v}>
                  {label}
                </option>
              ))}
            </select>
          </label>
          <label>
            颜色
            <input
              name="color"
              defaultValue={tags.color}
              required
              maxLength={40}
              onInput={(e) => e.currentTarget.setCustomValidity('')}
            />
          </label>
        </div>
        <details>
          <summary>更多标签（选填）</summary>
          <div className="field-pair optional">
            <label>
              图案
              <input name="pattern" defaultValue={tags.pattern ?? ''} maxLength={40} />
            </label>
            <label>
              版型
              <input name="fit" defaultValue={tags.fit ?? ''} maxLength={40} />
            </label>
            <label>
              厚薄
              <select name="warmth" defaultValue={tags.warmth ?? ''}>
                <option value="">未指定</option>
                {Object.entries(warmths).map(([v, label]) => (
                  <option key={v} value={v}>
                    {label}
                  </option>
                ))}
              </select>
            </label>
            <label>
              风格标签
              <input
                name="style"
                defaultValue={tags.style_tags?.join('，') ?? ''}
                placeholder="多个标签用逗号分隔"
                onInput={(e) => e.currentTarget.setCustomValidity('')}
              />
            </label>
          </div>
        </details>
      </fieldset>
      <button className="btn primary full" type="submit" disabled={busy}>
        {busy ? '正在处理…' : uncertain ? '核对入库结果' : '确认入库'}
        <Icon name="arrow" size={17} />
      </button>
    </form>
  );
}

export function ImportPanel({ onSaved }: { onSaved: (garment: Garment, file: File) => void }) {
  const [flow, setFlow] = useState<Flow>({ kind: 'idle' });
  const [info, setInfo] = useState('');
  const [issue, setIssue] = useState<ApiError | null>(null);
  const [saving, setSaving] = useState(false);
  const [uncertain, setUncertain] = useState(false);
  const [dragging, setDragging] = useState(false);
  const input = useRef<HTMLInputElement>(null);
  const action = useRef<AbortController | null>(null);
  const savingLock = useRef(false);
  useEffect(() => () => action.current?.abort(), []);
  function reset(message = '') {
    action.current?.abort();
    action.current = null;
    setSaving(false);
    setFlow({ kind: 'idle' });
    setInfo(message);
    setIssue(null);
    setUncertain(false);
    setDragging(false);
  }
  async function run(task: AnalysisTask) {
    action.current?.abort();
    const ctrl = new AbortController();
    action.current = ctrl;
    setInfo('');
    setIssue(null);
    setDragging(false);
    try {
      const result = await recognize(task, ctrl.signal, (message) => {
        if (!ctrl.signal.aborted) setFlow({ kind: 'working', task, message });
      });
      if (!ctrl.signal.aborted) setFlow({ kind: 'review', file: task.file, ...result });
    } catch (e) {
      if (!ctrl.signal.aborted) setFlow({ kind: 'failed', task, error: asError(e) });
    }
  }
  function pick(file: File | undefined) {
    if (!file || flow.kind !== 'idle') return;
    setDragging(false);
    setInfo('');
    const problem = validatePhoto(file);
    if (problem) {
      setIssue(new ApiError(problem, 'INVALID_FILE', false));
      return;
    }
    void run({ file, key: crypto.randomUUID() });
  }
  async function chooseSample() {
    action.current?.abort();
    const ctrl = new AbortController();
    action.current = ctrl;
    setIssue(null);
    setInfo('正在读取示例上衣…');
    try {
      const res = await fetch('/sample-tee.png', { signal: ctrl.signal });
      if (!res.ok) throw new Error();
      const blob = await res.blob();
      if (!ctrl.signal.aborted) pick(new File([blob], '示例上衣.png', { type: 'image/png' }));
    } catch {
      if (!ctrl.signal.aborted) {
        setInfo('');
        setIssue(new ApiError('示例图片读取失败，可以改用自己的照片。', 'SAMPLE_UNAVAILABLE', false));
      }
    }
  }
  async function confirm(tags: Tags) {
    if (flow.kind !== 'review' || savingLock.current) return;
    savingLock.current = true;
    setSaving(true);
    setIssue(null);
    setInfo('');
    const ctrl = new AbortController();
    action.current = ctrl;
    try {
      // POST /garments has no idempotency contract: after an ambiguous response, check by image_id before another POST.
      const garment = uncertain
        ? (await wardrobe.list(ctrl.signal)).data.items.find((g) => g.image_id === flow.imageId)
        : (await wardrobe.confirm(flow.imageId, tags, ctrl.signal)).data;
      if (ctrl.signal.aborted) return;
      if (!garment) {
        setUncertain(false);
        setInfo('衣橱中未查到这件衣物，可以重新确认。');
        return;
      }
      onSaved(garment, flow.file);
      reset(`已入库：${garment.tags.color} · ${categories[garment.tags.category]}。`);
    } catch (e) {
      if (ctrl.signal.aborted) return;
      const err = asError(e);
      setIssue(err);
      if (uncertain || !err.status || err.status >= 500 || (err.status >= 200 && err.status < 300)) {
        setUncertain(true);
        setInfo('尚不能确定是否入库，请先核对结果，避免重复保存。');
      }
    } finally {
      savingLock.current = false;
      if (!ctrl.signal.aborted && action.current === ctrl) setSaving(false);
    }
  }
  const active = flow.kind === 'review' ? (saving ? 2 : 1) : 0;
  return (
    <section className="panel import" id="import" aria-labelledby="import-title">
      <header className="panel-header">
        <div>
          <p className="eyebrow">01 / INTAKE</p>
          <h2 id="import-title">单品入库</h2>
        </div>
        <span className="section-icon">
          <Icon name="photo" size={22} />
        </span>
      </header>
      <ol className="steps" aria-label="入库步骤">
        {['选择照片', '核对标签', '确认入库'].map((s, i) => (
          <li key={s} aria-current={i === active ? 'step' : undefined} className={i <= active ? 'on' : ''}>
            <span>{i < active ? <Icon name="check" size={11} /> : i + 1}</span>
            {s}
          </li>
        ))}
      </ol>
      {info && (
        <p className="notice" role="status">
          {info}
        </p>
      )}
      {issue && <ErrorBox error={issue} />}
      {flow.kind === 'idle' ? (
        <>
          <input
            ref={input}
            type="file"
            accept="image/jpeg,image/png"
            aria-label="衣物照片"
            hidden
            onChange={(e) => {
              pick(e.target.files?.[0]);
              e.target.value = '';
            }}
          />
          <div
            className={`dropzone${dragging ? ' drag' : ''}`}
            onDragOver={(e) => {
              e.preventDefault();
              setDragging(true);
            }}
            onDragLeave={(e) => {
              if (!(e.relatedTarget instanceof Node) || !e.currentTarget.contains(e.relatedTarget))
                setDragging(false);
            }}
            onDrop={(e) => {
              e.preventDefault();
              pick(e.dataTransfer.files[0]);
            }}
          >
            <SamplePrint />
            <h3>放入一张衣物照片</h3>
            <p>拖到这里，或从设备中选择</p>
            <div className="drop-actions">
              <button className="btn primary" type="button" onClick={() => input.current?.click()}>
                <Icon name="plus" size={16} />
                选择照片
              </button>
              <button className="btn secondary" type="button" onClick={() => void chooseSample()}>
                用示例上衣
              </button>
            </div>
            <small>JPG / PNG · 最大 10 MB</small>
          </div>
          <p className="footnote">
            <span />
            每次识别一件衣物，确认标签后才会加入衣橱。
          </p>
        </>
      ) : (
        <>
          <div className="selected">
            <div className="selected-img">
              <Photo file={flow.kind === 'review' ? flow.file : flow.task.file} alt="本次选择的衣物" />
            </div>
            <div className="selected-copy">
              <small>已选照片</small>
              <strong>{flow.kind === 'review' ? flow.file.name : flow.task.file.name}</strong>
            </div>
            <button className="text-btn" type="button" disabled={saving} onClick={() => reset()}>
              放弃本次导入
            </button>
          </div>
          {flow.kind === 'working' && (
            <p className="progress" role="status">
              <i />
              {flow.message}
            </p>
          )}
          {flow.kind === 'failed' && (
            <>
              <ErrorBox error={flow.error} />
              {flow.error.retryable && (
                <button className="btn secondary" type="button" onClick={() => void run(flow.task)}>
                  重试识别
                </button>
              )}
            </>
          )}
          {flow.kind === 'review' && (
            <TagForm
              key={flow.imageId}
              tags={flow.tags}
              busy={saving}
              uncertain={uncertain}
              onConfirm={(tags) => void confirm(tags)}
            />
          )}
        </>
      )}
    </section>
  );
}
