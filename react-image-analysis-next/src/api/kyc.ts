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

export interface KycUploadResult {
  key: string; // stored in dealer_kyc_document.file_url
  url: string; // short-lived presigned URL for preview
}

// Upload a KYC document (PDF/JPG/PNG) to S3 via the backend. axios sets the multipart
// boundary; the auth header is added by the shared client interceptor.
export async function uploadKycDocument(file: File, documentType?: string): Promise<KycUploadResult> {
  const form = new FormData();
  form.append('file', file);
  if (documentType) form.append('documentType', documentType);
  const { data } = await client.post<Envelope<KycUploadResult>>('/kyc/upload', form);
  return unwrap(data);
}

// Fresh presigned URL to view a previously stored KYC object (by its key/file_url).
export async function getKycViewUrl(key: string): Promise<string> {
  const { data } = await client.get<Envelope<{ url: string }>>('/kyc/url', { params: { key } });
  return unwrap(data).url;
}
