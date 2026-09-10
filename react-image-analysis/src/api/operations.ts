import client from '@/api/client';

interface Envelope<T> { error: boolean; result: T; msg: string; }
function unwrap<T>(body: Envelope<T>): T {
  if (body.error) throw new Error(body.msg);
  return body.result;
}

export interface StatusChangeResult {
  applied: boolean;
  requestId?: number;
  levels?: { level: number; approverRole: string }[];
}

export interface ApprovalRow {
  level: number;
  approver_role: string;
  decision: 'pending' | 'approved' | 'rejected';
  approver_id: number | null;
  remarks: string | null;
  decided_at: string | null;
}

export interface StatusRequest {
  id: number;
  order_id: number;
  order_number: string;
  from_status_id: number;
  from_status: string;
  to_status_id: number;
  to_status: string;
  requested_by: number;
  remarks: string | null;
  status: 'pending' | 'approved' | 'rejected' | 'cancelled';
  current_level: number;
  total_levels: number;
  created_at: string;
  approvals: ApprovalRow[];
}

export interface OpsSummary {
  // Orders are code-based now; RFQs stay id-based.
  orders: { total: number; value: number; byStatus: { code: string; name: string; count: number; value: number }[] };
  rfqs: { total: number; byStatus: { code: string; name: string; count: number }[] };
  pendingApprovals: number;
  recent: { id: number; order_id: number; order_number: string; from_status: string | null; to_status: string; changed_by: number; created_at: string }[];
}

export async function getOpsSummary(): Promise<OpsSummary> {
  const { data } = await client.get<Envelope<OpsSummary>>('/ops/summary');
  return unwrap(data);
}

// Orders send a status CODE (string), RFQs a status id — the backend accepts either.
export async function requestStatus(name: string, id: string, toStatus: string | number, remarks: string): Promise<StatusChangeResult> {
  const { data } = await client.post<Envelope<StatusChangeResult>>(`/ops/${name}/${id}/status`, { toStatus, remarks });
  return unwrap(data);
}

export async function listStatusRequests(status?: string): Promise<StatusRequest[]> {
  const { data } = await client.get<Envelope<StatusRequest[]>>('/ops/status-requests', { params: { status } });
  return unwrap(data);
}

export async function decideStatusRequest(requestId: number, decision: 'approved' | 'rejected', remarks: string): Promise<{ requestStatus: string; applied: boolean }> {
  const { data } = await client.post<Envelope<{ requestStatus: string; applied: boolean }>>(`/ops/status-requests/${requestId}/decide`, { decision, remarks });
  return unwrap(data);
}
