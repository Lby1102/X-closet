import { useState } from 'react';
import type { Garment, Outfit } from '../wardrobe';
import { asError } from '../wardrobe';
import styles from '../styles/features.module.css';

export function FeatureError({ error }: { error: unknown }) {
  const value = asError(error);
  return (
    <div className={`${styles.notice} ${styles.error}`} role="alert">
      <strong>{value.message}</strong>
      <small>
        {value.code}
        {value.requestId ? ` · ${value.requestId}` : ''}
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
  onFeedback,
  onTryOn,
}: {
  outfit: Outfit;
  garments: Garment[];
  onFeedback?: (action: 'like' | 'dislike') => void;
  onTryOn?: (garmentId: string) => void;
}) {
  const selected = outfit.garment_ids
    .map((id) => garments.find((garment) => garment.garment_id === id))
    .filter((garment): garment is Garment => Boolean(garment));
  return (
    <article className={styles.outfitCard}>
      <strong>{outfit.outfit_id}</strong>
      <div className={styles.outfitImages}>
        {selected.map((garment) => (
          <button
            type="button"
            key={garment.garment_id}
            className={styles.imageFrame}
            onClick={() => onTryOn?.(garment.garment_id)}
            title={onTryOn ? '选择此单品试穿' : undefined}
          >
            <FallbackImage src={garment.image_url} alt={`${garment.tags.color}衣物`} />
          </button>
        ))}
      </div>
      <p className={styles.muted}>{outfit.reason || '暂无搭配说明'}</p>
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
          {onTryOn && <span className={styles.muted}>点击图片选择试穿单品</span>}
        </div>
      )}
    </article>
  );
}
