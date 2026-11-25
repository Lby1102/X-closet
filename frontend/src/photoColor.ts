// A conservative suggestion for the offline Mock, not a garment detector. Work on a
// small grid, using a uniform/transparent rim as background and the middle as the subject.
type RGB = [number, number, number];
const size = 48;

function colorName([r, g, b]: RGB): string {
  const high = Math.max(r, g, b),
    low = Math.min(r, g, b),
    span = high - low;
  if (high < 48) return '黑色';
  if (span < 20) return low >= 216 ? '白色' : '灰色';
  const hue =
    ((high === r ? (g - b) / span : high === g ? 2 + (b - r) / span : 4 + (r - g) / span) * 60 + 360) % 360;
  if (hue < 15 || hue >= 345) return r > 190 && low > 115 ? '粉色' : '红色';
  if (hue < 55 && low > 145 && span < 80) return '米色';
  if (hue < 46) return high < 170 ? '棕色' : '橙色';
  if (hue < 68) return '黄色';
  if (hue < 168) return '绿色';
  if (hue < 192) return '青色';
  if (hue < 255) return span / high < 0.38 ? '灰蓝' : '蓝色';
  return hue > 305 && high > 180 && low > 105 ? '粉色' : '紫色';
}

function similar(a: RGB, b: RGB) {
  return a.every((v, i) => Math.abs(v - b[i]) <= 28);
}

function dominantForeground(data: Uint8ClampedArray): string | null {
  const rim: RGB[] = [],
    center: RGB[] = [];
  let rimCount = 0,
    clearRim = 0,
    centerCount = 0;
  for (let y = 0; y < size; y++) {
    for (let x = 0; x < size; x++) {
      const i = (y * size + x) * 4;
      const rgb: RGB = [data[i], data[i + 1], data[i + 2]];
      const alpha = data[i + 3];
      if (x < 2 || y < 2 || x >= size - 2 || y >= size - 2) {
        rimCount++;
        if (alpha < 32) clearRim++;
        if (alpha >= 224) rim.push(rgb);
      } else if (x >= size / 4 && x < (3 * size) / 4 && y >= size / 4 && y < (3 * size) / 4) {
        centerCount++;
        if (alpha >= 224) center.push(rgb);
      }
    }
  }
  let foreground = center;
  if (clearRim < rimCount * 0.75) {
    if (rim.length < rimCount * 0.75) return null;
    const median = (channel: number) =>
      rim.map((p) => p[channel]).sort((a, b) => a - b)[Math.floor(rim.length / 2)];
    const background: RGB = [median(0), median(1), median(2)];
    if (rim.filter((p) => similar(p, background)).length < rimCount * 0.75) return null;
    foreground = center.filter((p) => !similar(p, background));
  }
  // Too little foreground or competing color families: abstain rather than prefill the background.
  if (foreground.length < centerCount * 0.35) return null;
  const counts = new Map<string, number>();
  for (const rgb of foreground) {
    const name = colorName(rgb);
    counts.set(name, (counts.get(name) ?? 0) + 1);
  }
  for (const [name, count] of counts) if (count >= foreground.length * 0.7) return name;
  return null;
}

export async function estimatePhotoColor(file: File): Promise<string | null> {
  let bitmap: ImageBitmap | undefined;
  try {
    bitmap = await createImageBitmap(file, { resizeWidth: size, resizeHeight: size });
    const canvas = document.createElement('canvas');
    canvas.width = canvas.height = size;
    const ctx = canvas.getContext('2d');
    if (!ctx) return null;
    ctx.drawImage(bitmap, 0, 0, size, size);
    return dominantForeground(ctx.getImageData(0, 0, size, size).data);
  } catch {
    // Bad/unsupported image or unavailable canvas: manual entry is still available.
    return null;
  } finally {
    bitmap?.close();
  }
}
