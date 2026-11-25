import { useCallback, useEffect, useRef, useState } from 'react';
import { ErrorBox, ImportPanel } from './ImportPanel';
import { ApiError, asError, categories, userId, wardrobe } from './wardrobe';
import type { Garment } from './wardrobe';
import { Icon, Photo } from './Visuals';

export function App() {
  const [items, setItems] = useState<Garment[] | null>(null);
  const [error, setError] = useState<ApiError | null>(null);
  const [loading, setLoading] = useState(true);
  // Bound memory use on the Mock, which has no /media handler. Nothing is stored on disk.
  const [previews, setPreviews] = useState<ReadonlyMap<string, File>>(() => new Map());
  const listRequest = useRef<AbortController | null>(null);
  const reload = useCallback(async () => {
    listRequest.current?.abort();
    const ctrl = new AbortController();
    listRequest.current = ctrl;
    setLoading(true);
    setError(null);
    try {
      const reply = await wardrobe.list(ctrl.signal);
      if (!ctrl.signal.aborted) setItems(reply.data.items);
    } catch (e) {
      if (!ctrl.signal.aborted) setError(asError(e));
    } finally {
      if (!ctrl.signal.aborted) setLoading(false);
    }
  }, []);
  useEffect(() => {
    void reload();
    return () => listRequest.current?.abort();
  }, [reload]);
  function saved(garment: Garment, file: File) {
    setPreviews((old) => new Map([...Array.from(old).slice(-3), [garment.image_id, file]]));
    setItems((old) => [garment, ...(old ?? []).filter((g) => g.garment_id !== garment.garment_id)]);
    void reload();
  }
  return (
    <>
      <a className="skip" href="#main">
        跳至衣橱
      </a>
      <header className="topbar">
        <div className="shell bar-inner">
          <div className="brand">
            <img src="/hanger.svg" width="34" height="34" alt="" />
            <b>X Closet</b>
            <span className="brand-sep" />
            <span className="brand-sub">个人衣橱</span>
          </div>
          <div className="user-tag">
            <span className="user-mark" aria-hidden="true" />
            演示用户 <code>{userId}</code>
          </div>
        </div>
      </header>
      <main id="main" className="shell">
        <section className="hero" aria-labelledby="title">
          <div>
            <p className="eyebrow">
              <span className="rule" />
              WARDROBE / 衣物档案
            </p>
            <h1 id="title">
              我的衣橱<span aria-hidden="true">.</span>
            </h1>
            <p>上传单品照片，核对标签后收入衣橱。</p>
          </div>
          <div className="count">
            <span className="eyebrow">COLLECTION</span>
            <div>
              <strong>{items ? String(items.length).padStart(2, '0') : '—'}</strong>
              <span>件已入库</span>
            </div>
          </div>
        </section>
        <div className="workspace">
          <ImportPanel onSaved={saved} />
          <section className="panel collection" aria-labelledby="collection-title">
            <header className="panel-header">
              <div>
                <p className="eyebrow">02 / COLLECTION</p>
                <h2 id="collection-title">已入库衣物</h2>
              </div>
              <button
                className="btn small secondary"
                type="button"
                disabled={loading}
                onClick={() => void reload()}
              >
                <Icon name="refresh" size={15} />
                刷新
              </button>
            </header>
            {error && <ErrorBox error={error} />}
            {loading && (
              <p className="muted" role="status">
                正在读取衣橱…
              </p>
            )}
            {!loading && !error && items?.length === 0 && (
              <div className="empty">
                <span className="rack">
                  <Icon name="rack" size={52} />
                </span>
                <h3>衣架还是空的</h3>
                <p>确认入库后，第一件衣物会出现在这里。</p>
              </div>
            )}
            {items && items.length > 0 && (
              <ul className="garments" aria-label="已确认单品">
                {items.map((g) => (
                  <li key={g.garment_id}>
                    <div className="swatch">
                      <Photo
                        file={previews.get(g.image_id)}
                        src={g.image_url}
                        alt={`${g.tags.color}衣物`}
                        category={g.tags.category}
                      />
                    </div>
                    <div className="garment-copy">
                      <small>{g.garment_id}</small>
                      <h3>
                        {g.tags.color} · {categories[g.tags.category]}
                      </h3>
                      <div className="chips">
                        {[g.tags.pattern, g.tags.fit, ...(g.tags.style_tags ?? [])]
                          .filter((v, i, a) => v && a.indexOf(v) === i)
                          .map((t) => (
                            <span key={t}>{t}</span>
                          ))}
                      </div>
                    </div>
                  </li>
                ))}
              </ul>
            )}
            <div className="collection-foot">
              <span className="dot" />
              仅展示已确认入库的单品
            </div>
          </section>
        </div>
      </main>
    </>
  );
}
