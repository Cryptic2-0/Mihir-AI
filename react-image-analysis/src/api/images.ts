import client from '@/api/client';

interface Envelope<T> {
  error: boolean;
  result: T;
  msg: string;
}
function unwrap<T>(body: Envelope<T>): T {
  if (body.error) throw new Error(body.msg);
  return body.result;
}

export type Density = 'mdpi' | 'hdpi' | 'xhdpi' | 'xxhdpi';
// Low → high DPI. xxhdpi is the mandatory master; the others fall back to it.
export const DENSITIES: Density[] = ['mdpi', 'hdpi', 'xhdpi', 'xxhdpi'];

export interface DensityUpload {
  density: Density;
  key: string;
  uploadUrl: string; // presigned S3 PUT URL
}

export interface ProductUploadUrls {
  fileName: string;
  contentType: string;
  bucket: string;
  uploads: DensityUpload[];
  /** Density-agnostic URL to store on the variant; contains a `{density}` token. */
  publicUrl: string;
  densityPlaceholder: string;
  expiresInSec: number;
}

// Ask the CRM backend for presigned PUT URLs (one per density) for a product image.
export async function getProductImageUploadUrls(
  fileName: string,
  contentType: string,
  densities: Density[] = DENSITIES,
): Promise<ProductUploadUrls> {
  const { data } = await client.post<Envelope<ProductUploadUrls>>('/images/product-upload-urls', {
    fileName,
    contentType,
    densities,
  });
  return unwrap(data);
}

// Upload a file straight to S3 with a presigned PUT URL. Uses plain fetch, NOT the
// axios client — the presigned signature already authorizes the request, and adding
// our Authorization header would break it. Content-Type must match what was signed.
export async function putToS3(uploadUrl: string, file: Blob, contentType: string): Promise<void> {
  const res = await fetch(uploadUrl, {
    method: 'PUT',
    body: file,
    headers: { 'Content-Type': contentType },
  });
  if (!res.ok) {
    throw new Error(`S3 upload failed (${res.status})`);
  }
}
