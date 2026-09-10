import client from '@/api/client';

// Bridges the CAS dealer master into the catalogue dealer mirror. The catalogue
// "New Dealer" flow picks a CAS dealer (not yet imported), then reviews the
// pre-filled fields before saving via the generic aggregate create.

export interface CasDealerCandidate {
  id: number;
  username: string;
  firm_name: string;
  sap_id: string | null;
  mobile: string | null;
  city: string | null;
  state: string | null;
  is_active: number;
}

export interface CasCandidatesResult {
  rows: CasDealerCandidate[];
  total: number;
  page: number;
  pageSize: number;
}

// Fields mapped from a CAS dealer, shaped to seed the catalogue dealer form.
export interface CatalogueDealerPrefill {
  dealer_code: string;
  dealer_name: string;
  external_ref: string | null;
  mobile: string | null;
  email: string | null;
  gstin: string | null;
  city: string | null;
  state: string | null;
  pincode: string | null;
  status: string;
  is_active: number;
}

interface Envelope<T> {
  error: boolean;
  result: T;
  msg: string;
}

function unwrap<T>(body: Envelope<T>): T {
  if (body.error) throw new Error(body.msg);
  return body.result;
}

// CAS dealers not yet mirrored into catalogue (search + paged).
export async function getCasCandidates(
  q: string,
  page: number,
  pageSize = 25,
): Promise<CasCandidatesResult> {
  const params: Record<string, string | number> = { page, pageSize };
  if (q && q.trim()) params.q = q.trim();
  const { data } = await client.get<Envelope<CasCandidatesResult>>(
    '/catalogue/dealer/cas-candidates',
    { params },
  );
  return unwrap(data);
}

// Mapped catalogue-dealer fields for one CAS dealer (to pre-fill the review form).
export async function getCasPrefill(casId: string | number): Promise<CatalogueDealerPrefill | null> {
  const { data } = await client.get<Envelope<CatalogueDealerPrefill | null>>(
    `/catalogue/dealer/cas-prefill/${casId}`,
  );
  return unwrap(data);
}
