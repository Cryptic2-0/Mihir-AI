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

export interface DealerSummary {
  id: number;
  firm_name: string;
  district_name: string | null;
}

// Parent-dealer summary (firm name + district) for the parent picker hint.
export async function getDealerSummary(id: string | number): Promise<DealerSummary | null> {
  const { data } = await client.get<Envelope<DealerSummary | null>>(`/dealer/${id}/summary`);
  return unwrap(data);
}

export interface StageChangeResult {
  id: number;
  from: string;
  to: string;
  is_active: number;
}

// Ask the backend rule engine to move a dealer to a stage. Rejections surface as a
// thrown Error with the failed-rule message.
export async function changeDealerStage(id: string | number, to: string): Promise<StageChangeResult> {
  const { data } = await client.post<Envelope<StageChangeResult>>(`/dealer/${id}/stage`, { to });
  return unwrap(data);
}

export const DEALER_STAGES = ['SURVEY', 'PROSPECTIVE', 'ACTIVE', 'INACTIVE', 'REJECTED', 'DORMANT'] as const;
