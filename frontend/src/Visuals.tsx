import { useEffect, useState } from 'react';
import type { ReactNode } from 'react';
import type { Category } from './wardrobe';

const paths = {
  plus: <path d="M12 5v14M5 12h14" />,
  refresh: (
    <>
      <path d="M19 8a8 8 0 1 0 .5 7M19 3v5h-5" />
    </>
  ),
  check: <path d="m5 12 4 4 10-10" />,
  arrow: <path d="M4 12h15m-6-6 6 6-6 6" />,
  rack: (
    <>
      <path d="M4 21V4m16 17V4M3 5h18M3 20h3m12 0h3M12 6v4l-5 3a.7.7 0 0 0 .4 1.3h9.2A.7.7 0 0 0 17 13l-5-3" />
    </>
  ),
  photo: (
    <>
      <rect x="3" y="3" width="18" height="18" rx="4" />
      <circle cx="8.5" cy="8.5" r="1.5" />
      <path d="m4 17 5-5 3 3 3.5-4 4.5 5" />
    </>
  ),
} satisfies Record<string, ReactNode>;
export function Icon({ name, size = 18 }: { name: keyof typeof paths; size?: number }) {
  return (
    <svg
      aria-hidden="true"
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.65"
      strokeLinecap="round"
      strokeLinejoin="round"
    >
      {paths[name]}
    </svg>
  );
}
const outlines: Record<Category, string> = {
  top: 'M26 16 16 20 7 32l10 8 5-6v23h28V34l5 6 10-8-9-12-10-4q-10 12-20 0Z',
  bottom: 'M22 15h28l4 44H40l-4-28-4 28H18Z',
  dress: 'M27 14h5q4 7 8 0h5l3 14-7 9 13 22H18l13-22-7-9Z',
  outerwear: 'm27 15-11 6-7 31 10 3 5-19-2 23h28l-2-23 5 19 10-3-7-31-11-6-9 8Z M36 23v36',
  shoes: 'm12 32 12 5 9-8 7 10 15 5q7 1 6 10H11q-3-9 1-22Z M11 49h50',
};
export function Sketch({ category = 'top' }: { category?: Category }) {
  return (
    <svg
      aria-hidden="true"
      viewBox="0 0 72 72"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.7"
      strokeLinecap="round"
      strokeLinejoin="round"
    >
      <path d={outlines[category]} />
      {category === 'top' && (
        <>
          <path d="M26 16q5 16 20 0M25 53h22" />
          <path d="m15 36-5-4m51 0-6 4" opacity=".6" />
        </>
      )}
    </svg>
  );
}
export function SamplePrint() {
  return (
    <div className="sample-print" aria-hidden="true">
      <i />
      <div className="paper">
        <span>XC—01</span>
        <Sketch />
        <b />
      </div>
    </div>
  );
}
// Local previews live only in browser memory. Revoke URLs on replacement/unmount.
export function Photo({
  file,
  src,
  alt,
  category,
}: {
  file?: File;
  src?: string;
  alt: string;
  category?: Category;
}) {
  const [blob, setBlob] = useState<{ file: File; url: string }>();
  const [broken, setBroken] = useState<string>();
  useEffect(() => {
    if (!file) return;
    const url = URL.createObjectURL(file);
    setBlob({ file, url });
    return () => URL.revokeObjectURL(url);
  }, [file]);
  const url = file ? (file === blob?.file ? blob.url : undefined) : src;
  return url && url !== broken ? (
    <img src={url} alt={alt} onError={() => setBroken(url)} />
  ) : (
    <span className="fallback" role="img" aria-label={`${alt}（暂无照片预览）`}>
      <Sketch category={category} />
    </span>
  );
}
