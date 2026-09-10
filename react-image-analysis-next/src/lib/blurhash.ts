import { encode } from 'blurhash';

// Re-export the official decoder/validator so the panel has a single blurhash entry point.
export { decode, isBlurhashValid } from 'blurhash';

// Uses the official BlurHash encoder (https://github.com/woltapp/blurhash) to
// compute a hash from an image File in the browser. The result fills
// product_variant.image_blur_hash so clients can show a blurred placeholder
// while the real image loads.

/**
 * Compute a BlurHash from an image File. Downscales to a small bitmap first
 * (fast, and plenty of detail for a blur placeholder), then runs the reference
 * `encode`. componentX/Y ∈ [1..9] control the detail (4×3 is a good default).
 */
export async function blurHashFromFile(file: File, componentX = 4, componentY = 3): Promise<string> {
  const bitmap = await createImageBitmap(file);
  try {
    const targetW = 32;
    const targetH = Math.max(1, Math.round((bitmap.height / bitmap.width) * targetW)) || 1;
    const canvas = document.createElement('canvas');
    canvas.width = targetW;
    canvas.height = targetH;
    const ctx = canvas.getContext('2d');
    if (!ctx) throw new Error('Canvas 2D context unavailable');
    ctx.drawImage(bitmap, 0, 0, targetW, targetH);
    const { data } = ctx.getImageData(0, 0, targetW, targetH);
    return encode(data, targetW, targetH, componentX, componentY);
  } finally {
    bitmap.close?.();
  }
}
