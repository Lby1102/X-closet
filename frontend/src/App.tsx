import { useCallback, useEffect, useRef, useState } from 'react';
import { ErrorBox, ImportPanel } from './ImportPanel';
import { ApiError, asError, categories, userId, wardrobe } from './wardrobe';
import type { Garment, Outfit } from './wardrobe';
import { Icon, Photo } from './Visuals';
import { RecommendationPage } from './pages/RecommendationPage';
import { PreferencesPage } from './pages/PreferencesPage';
import { FeedbackPage, PlanningPage } from './pages/PlanningFeedbackPages';
import { HealthCard, RoutingPage, TryOnPage } from './pages/UtilityPages';
import styles from './styles/features.module.css';

type Page = 'wardrobe' | 'recommendation' | 'preferences' | 'feedback' | 'planning' | 'route' | 'tryon';
const navigation: { id: Page; label: string }[] = [
  { id: 'wardrobe', label: '衣橱' },
  { id: 'recommendation', label: '推荐' },
  { id: 'preferences', label: '偏好' },
  { id: 'feedback', label: '反馈' },
  { id: 'planning', label: '多日规划' },
  { id: 'route', label: '路由入口' },
  { id: 'tryon', label: '试穿' },
];

export function App() {
  const [items, setItems] = useState<Garment[] | null>(null);
  const [error, setError] = useState<ApiError | null>(null);
  const [loading, setLoading] = useState(true);
  const [page, setPage] = useState<Page>('wardrobe');
  const [previews, setPreviews] = useState<ReadonlyMap<string, File>>(() => new Map());
  const [outfits, setOutfits] = useState<Outfit[]>([]);
  const [routeArguments, setRouteArguments] = useState<Record<string, unknown>>({});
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
    } catch (cause) {
      if (!ctrl.signal.aborted) setError(asError(cause));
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
  const garments = items ?? [];
  return (
    <>
      <a className="skip" href="#main">
        跳至内容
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
              <span className="rule" />X CLOSET / 个人穿搭
            </p>
            <h1 id="title">
              我的衣橱<span aria-hidden="true">.</span>
            </h1>
            <p>保留原有单品入库入口，继续从衣橱开始。</p>
          </div>
          <div className="count">
            <span className="eyebrow">COLLECTION</span>
            <div>
              <strong>{items ? String(items.length).padStart(2, '0') : '—'}</strong>
              <span>件已入库</span>
            </div>
          </div>
        </section>
        <nav className={styles.tabs} aria-label="主要功能">
          {navigation.map((item) => (
            <button
              type="button"
              key={item.id}
              className={`${styles.tab} ${page === item.id ? styles.tabActive : ''}`}
              aria-current={page === item.id ? 'page' : undefined}
              onClick={() => setPage(item.id)}
            >
              {item.label}
            </button>
          ))}
        </nav>
        <div className={styles.featureGrid}>
          {page === 'wardrobe' && (
            <div className="workspace">
              <ImportPanel onSaved={saved} />
              <section className="panel collection" aria-labelledby="collection-title">
                <header className="panel-header">
                  <div>
                    <p className="eyebrow">COLLECTION / 衣物档案</p>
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
                    {items.map((garment) => (
                      <li key={garment.garment_id}>
                        <div className="swatch">
                          <Photo
                            file={previews.get(garment.image_id)}
                            src={garment.image_url}
                            alt={`${garment.tags.color}衣物`}
                            category={garment.tags.category}
                          />
                        </div>
                        <div className="garment-copy">
                          <small>{garment.garment_id}</small>
                          <h3>
                            {garment.tags.color} · {categories[garment.tags.category]}
                          </h3>
                          <div className="chips">
                            {[garment.tags.pattern, garment.tags.fit, ...(garment.tags.style_tags ?? [])]
                              .filter((value, index, all) => value && all.indexOf(value) === index)
                              .map((tag) => (
                                <span key={tag}>{tag}</span>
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
          )}
          {page === 'recommendation' && (
            <RecommendationPage garments={garments} onOutfits={setOutfits} initial={routeArguments} />
          )}
          {page === 'preferences' && <PreferencesPage />}
          {page === 'feedback' && <FeedbackPage outfits={outfits} garments={garments} />}
          {page === 'planning' && <PlanningPage garments={garments} initial={routeArguments} />}
          {page === 'route' && (
            <RoutingPage
              onNavigate={(next, arguments_) => {
                setRouteArguments(arguments_);
                setPage(next as Page);
              }}
            />
          )}
          {page === 'tryon' && <TryOnPage garments={garments} outfits={outfits} initial={routeArguments} />}
          <HealthCard />
        </div>
      </main>
    </>
  );
}
