import client from '@/api/client';

interface Envelope<T> { error: boolean; result: T; msg: string; }
function unwrap<T>(body: Envelope<T>): T {
  if (body.error) throw new Error(body.msg);
  return body.result;
}

// Filters shared by every dashboard summary (each endpoint applies what it can).
export interface DashFilters {
  lob?: string;
  date_from?: string;
  date_to?: string;
  state?: string;
  district?: string;
  order_type?: string;
  company?: string;
  as_on?: string;
}

export interface Bucket { key: string; label: string; count: number }

export interface StateLobCell { state: string; stateKey: string; lob: string; count: number }
export interface PeopleSummary {
  dealers: { total: number; active: number; inactive: number; byStage: Bucket[]; byRole: Bucket[]; byLob: Bucket[]; byState: Bucket[]; byStateLob: StateLobCell[] };
  employees: { total: number; active: number; inactive: number; byRole: Bucket[]; byDepartment: Bucket[] };
  customers: { total: number; active: number; inactive: number; byRole: Bucket[] };
}

export interface CatalogueSummary {
  products: { total: number; active: number; inactive: number; byCategory: Bucket[]; byLob: Bucket[] };
  variants: { total: number; byStatus: Bucket[]; byBrand: Bucket[]; byQualityTier: Bucket[] };
  suppliers: { total: number; active: number; inactive: number; byKind: Bucket[]; byApproval: Bucket[]; byPrimary: Bucket[] };
  brands: { total: number };
}

export interface OpsBucket { code: string; name: string; count: number; value: number }
export interface OrdersSummary {
  orders: {
    total: number; value: number;
    byStatus: OpsBucket[]; byType: OpsBucket[]; byPayment: OpsBucket[];
    byMonth: OpsBucket[]; byLob: OpsBucket[]; byPartyType: OpsBucket[];
  };
  rfqs: { total: number; byStatus: { code: string; name: string; count: number }[] };
  pendingApprovals: number;
  recent: { id: number; order_id: number; order_number: string; from_status: string | null; to_status: string; changed_by: number; created_at: string }[];
}

export interface ErpBucket { label: string; value: number }
export interface ErpMeta { companies: string[]; snapshots: string[] }
export interface ErpReceivables {
  asOn: string | null; total: number; dealers: number; overdue90: number;
  ageing: ErpBucket[]; byCompany: ErpBucket[]; byAccountGroup: ErpBucket[];
  topDealers: { sapId: string; label: string; value: number }[];
}
export interface ErpDispatch {
  value: number; count: number; quantity: number;
  byRegion: ErpBucket[]; byStatus: ErpBucket[]; bySource: ErpBucket[]; byMonth: ErpBucket[]; topMaterials: ErpBucket[];
}
export interface ErpStock { asOn: string | null; closing: number; receipts: number; issues: number; byMaterial: ErpBucket[] }

const params = (f: DashFilters) => ({ lob: f.lob || undefined, date_from: f.date_from || undefined, date_to: f.date_to || undefined, state: f.state || undefined, district: f.district || undefined, order_type: f.order_type || undefined, company: f.company || undefined, as_on: f.as_on || undefined });

export async function getPeopleSummary(f: DashFilters = {}): Promise<PeopleSummary> {
  const { data } = await client.get<Envelope<PeopleSummary>>('/dashboard/people', { params: params(f) });
  return unwrap(data);
}
export async function getCatalogueSummary(f: DashFilters = {}): Promise<CatalogueSummary> {
  const { data } = await client.get<Envelope<CatalogueSummary>>('/dashboard/catalogue', { params: params(f) });
  return unwrap(data);
}
export async function getOrdersSummary(f: DashFilters = {}): Promise<OrdersSummary> {
  const { data } = await client.get<Envelope<OrdersSummary>>('/dashboard/orders', { params: params(f) });
  return unwrap(data);
}
// ERP is fetched as three independent slices so each section renders as soon as it's
// ready — the heavy dispatch scan no longer holds up receivables/stock.
export async function getErpReceivables(f: DashFilters = {}): Promise<{ receivables: ErpReceivables; meta: ErpMeta }> {
  const { data } = await client.get<Envelope<{ receivables: ErpReceivables; meta: ErpMeta }>>('/dashboard/erp/receivables', { params: params(f) });
  return unwrap(data);
}
export async function getErpDispatch(f: DashFilters = {}): Promise<ErpDispatch> {
  const { data } = await client.get<Envelope<ErpDispatch>>('/dashboard/erp/dispatch', { params: params(f) });
  return unwrap(data);
}
export async function getErpStock(f: DashFilters = {}): Promise<ErpStock> {
  const { data } = await client.get<Envelope<ErpStock>>('/dashboard/erp/stock', { params: params(f) });
  return unwrap(data);
}
