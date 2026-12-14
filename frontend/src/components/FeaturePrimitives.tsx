import { useState } from 'react';
import type { Garment, Outfit } from '../wardrobe';
import { asError, categories, warmths } from '../wardrobe';
import styles from '../styles/features.module.css';

/** 单品的中文短标签，例如「蓝色上衣」「米色外套」——界面里不再出现内部编号。 */
export function garmentLabel(garment: Garment): string {
  const style = (garment.tags.style_tags ?? [])[0];
  const base = `${garment.tags.color}${categories[garment.tags.category]}`;
  return style ? `${base}（${style}）` : base;
}

export function FeatureError({ error }: { error: unknown }) {
  const value = asError(error);
  return (
    <div className={`${styles.notice} ${styles.error}`} role="alert">
      <strong>{value.message}</strong>
      <small>
        错误码 {value.code}
        {value.requestId ? ` · ${value.requestId}` : ''}
        {value.retryable ? '，可以重试' : ''}
      </small>
    </div>
  );
}

export function Warnings({ warnings }: { warnings?: string[] }) {
  if (!warnings?.length) return null;
  return (
    <ul className={styles.warningList} aria-label="服务提示">
      {warnings.map((warning) => (
        <li key={warning}>{warning}</li>
      ))}
    </ul>
  );
}

export function FallbackImage({ src, alt }: { src?: string | null; alt: string }) {
  const [failed, setFailed] = useState(!src);
  return failed ? (
    <div className={styles.imageFrame} role="img" aria-label={`${alt}图片缺失`}>
      <img src="/hanger.svg" alt="" />
    </div>
  ) : (
    <div className={styles.imageFrame}>
      <img src={src ?? ''} alt={alt} onError={() => setFailed(true)} />
    </div>
  );
}

export function OutfitCard({
  outfit,
  garments,
  label,
  onFeedback,
  onTryOn,
}: {
  outfit: Outfit;
  garments: Garment[];
  /** 方案编号（A / B …），由调用方给出；没有就只显示搭配本身。 */
  label?: string;
  onFeedback?: (action: 'like' | 'dislike') => void;
  onTryOn?: (garmentId: string) => void;
}) {
  const selected = outfit.garment_ids
    .map((id) => garments.find((garment) => garment.garment_id === id))
    .filter((garment): garment is Garment => Boolean(garment));
  const summary = selected.map(garmentLabel).join(' · ');
  return (
    <article className={styles.outfitCard} data-outfit-id={outfit.outfit_id}>
      <header className={styles.outfitHead}>
        {label && <span className={styles.outfitBadge}>方案 {label}</span>}
        <span className={styles.outfitCount}>{selected.length || outfit.garment_ids.length} 件单品</span>
      </header>
      <div className={styles.outfitImages}>
        {selected.map((garment) =>
          onTryOn ? (
            <button
              type="button"
              key={garment.garment_id}
              className={styles.imageFrame}
              onClick={() => onTryOn(garment.garment_id)}
              title={`用这件${categories[garment.tags.category]}试穿`}
              aria-label={garmentLabel(garment)}
            >
              <FallbackImage src={garment.image_url} alt={`${garment.tags.color}衣物`} />
            </button>
          ) : (
            <div key={garment.garment_id} className={styles.imageFrame} title={garmentLabel(garment)}>
              <FallbackImage src={garment.image_url} alt={`${garment.tags.color}衣物`} />
            </div>
          ),
        )}
        {selected.length === 0 && <p className={styles.muted}>这套搭配里的单品已不在当前衣橱中。</p>}
      </div>
      {summary && <p className={styles.outfitSummary}>{summary}</p>}
      <p className={styles.reason}>{outfit.reason || '暂无搭配说明'}</p>
      {selected.some((garment) => garment.tags.warmth) && (
        <p className={styles.outfitMeta}>
          厚薄：
          {selected
            .filter((garment) => garment.tags.warmth)
            .map(
              (garment) =>
                `${categories[garment.tags.category]}${warmths[garment.tags.warmth as keyof typeof warmths]}`,
            )
            .join('、')}
        </p>
      )}
      {(onFeedback || onTryOn) && (
        <div className={styles.actions}>
          {onFeedback && (
            <>
              <button className="btn secondary small" type="button" onClick={() => onFeedback('like')}>
                喜欢
              </button>
              <button className="btn secondary small" type="button" onClick={() => onFeedback('dislike')}>
                不喜欢
              </button>
            </>
          )}
          {onTryOn && <span className={styles.muted}>点图片选择试穿的单品</span>}
        </div>
      )}
    </article>
  );
}
