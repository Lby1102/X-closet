import { useCallback, useEffect, useRef, useState } from 'react';
import { ErrorBox, ImportPanel } from './ImportPanel';
import { ApiError, asError, categories, userId, wardrobe, warmths } from './wardrobe';
import type { Garment, Recommendation, RecommendationRequest } from './wardrobe';
import { Icon, Photo } from './Visuals';
import { RecommendationPage } from './pages/RecommendationPage';
import { PreferencesPage } from './pages/PreferencesPage';
import { FeedbackPage, PlanningPage } from './pages/PlanningFeedbackPages';
import { AssistantPage, TryOnPage, ServiceStatus } from './pages/UtilityPages';
import { loadCurrentRecommendation, loadPage, saveCurrentRecommendation, savePage } from './persistence';
import type { PageId } from './persistence';
import styles from './styles/features.module.css';

const navigation: { id: PageId; label: string; hint: string }[] = [
  { id: 'wardrobe', label: '衣橱', hint: '拍照入库、查看已确认的单品' },
  { id: 'recommendation', label: '推荐', hint: '按城市、日期和场景生成搭配' },
  { id: 'preferences', label: '偏好', hint: '喜欢的风格与明确的禁忌' },
  { id: 'feedback', label: '反馈', hint: '对已生成的搭配表达喜好' },
  { id: 'planning', label: '多日规划', hint: '出差、旅行时按行李上限打包' },
  { id: 'assistant', label: '智能助手', hint: '用一句话说清需求，自动跳到对应功能' },
  { id: 'tryon', label: '试穿', hint: '用本人照片预览搭配效果' },
];

export function App() {
  const [items, setItems] = useState<Garment[] | null>(null);
  const [error, setError] = useState<ApiError | null>(null);
  const [loading, setLoading] = useState(true);
  const [page, setPage] = useState<PageId>(() => loadPage());
  const [previews, setPreviews] = useState<ReadonlyMap<string, File>>(() => new Map());
  const [saved, setSaved] = useState(() => loadCurrentRecommendation());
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

  useEffect(() => {
    savePage(page);
  }, [page]);

  function onSaved(garment: Garment, file: File) {
    setPreviews((old) => new Map([...Array.from(old).slice(-3), [garment.image_id, file]]));
    setItems((old) => [garment, ...(old ?? []).filter((g) => g.garment_id !== garment.garment_id)]);
    void reload();
  }

  // 推荐结果提到 App 层并落盘：切换页面不再丢结果，刷新后还能接着看和反馈。
  function handleRecommendation(next: Recommendation | null, form?: RecommendationRequest | null) {
    const payload = next
      ? {
          recommendation: next,
          form: form ?? saved?.form ?? null,
          savedAt: new Date().toISOString(),
        }
      : null;
    saveCurrentRecommendation(payload);
    setSaved(payload);
  }

  const garments = items ?? [];
  const outfits = saved?.recommendation.outfits ?? [];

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
          <div className="user-tag" title={`当前演示账号：${userId}`}>
            <span className="user-mark" aria-hidden="true" />
            本机演示
          </div>
        </div>
      </header>
      <main id="main" className="shell">
        <section className="hero" aria-labelledby="title">
          <div>
            <h1 id="title">
              我的衣橱<span aria-hidden="true">.</span>
            </h1>
            <p>放进一件衣服，交给它安排今天的搭配。</p>
          </div>
          <div className="count">
            <span className="count-label">已入库</span>
            <div>
              <strong>{items ? String(items.length).padStart(2, '0') : '—'}</strong>
              <span>件</span>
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
              title={item.hint}
              onClick={() => setPage(item.id)}
            >
              {item.label}
            </button>
          ))}
        </nav>
        <div className={styles.featureGrid}>
          {page === 'wardrobe' && (
            <div className="workspace">
              <ImportPanel onSaved={onSaved} />
              <section className="panel collection" aria-labelledby="collection-title">
                <header className="panel-header">
                  <div>
                    <p className="eyebrow">衣物档案</p>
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
                    <p>放一张衣物照片进去，确认标签后就会挂在这里。</p>
                  </div>
                )}
                {items && items.length > 0 && (
                  <ul className="garments" aria-label="已确认单品">
                    {items.map((garment) => (
                      <li key={garment.garment_id} data-garment-id={garment.garment_id}>
                        <div className="swatch">
                          <Photo
                            file={previews.get(garment.image_id)}
                            src={garment.image_url}
                            alt={`${garment.tags.color}衣物`}
                            category={garment.tags.category}
                          />
                        </div>
                        <div className="garment-copy">
                          <h3>
                            {garment.tags.color} · {categories[garment.tags.category]}
                          </h3>
                          <div className="chips">
                            {[
                              garment.tags.warmth ? warmths[garment.tags.warmth] : null,
                              garment.tags.pattern,
                              garment.tags.fit,
                              ...(garment.tags.style_tags ?? []),
                            ]
                              .filter((value, index, all) => value && all.indexOf(value) === index)
                              .map((tag) => (
                                <span key={String(tag)}>{tag}</span>
                              ))}
                          </div>
                        </div>
                      </li>
                    ))}
                  </ul>
                )}
                <div className="collection-foot">
                  <span className="dot" />
                  只展示确认入库的单品
                </div>
              </section>
            </div>
          )}
          {page === 'recommendation' && (
            <RecommendationPage
              garments={garments}
              saved={saved}
              onSaved={handleRecommendation}
              initial={routeArguments}
            />
          )}
          {page === 'preferences' && <PreferencesPage />}
          {page === 'feedback' && <FeedbackPage outfits={outfits} garments={garments} />}
          {page === 'planning' && <PlanningPage garments={garments} initial={routeArguments} />}
          {page === 'assistant' && (
            <AssistantPage
              onNavigate={(next, arguments_) => {
                setRouteArguments(arguments_);
                setPage(next as PageId);
              }}
            />
          )}
          {page === 'tryon' && <TryOnPage garments={garments} outfits={outfits} initial={routeArguments} />}
          <ServiceStatus />
        </div>
      </main>
    </>
  );
}
