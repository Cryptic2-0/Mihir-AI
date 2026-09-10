import client from './client';

interface Envelope<T> { error: boolean; result: T; msg: string; }

export interface ShippingOption {
  provider: string;
  providerName: string;
  rateId: number;
  vehicleTypeCode: string;
  vehicleMinMt: number;
  vehicleMaxMt: number;
  kmMin: number;
  kmMax: number;
  appliedBasis: string;
  appliedRate: number;
  chargeAmount: number;
  currency: string;
}

export interface ShippingEstimate {
  request: {
    destAddress: { addressLine1: string | null; addressLine2: string | null; city: string | null; district: string | null; state: string | null; pincode: string | null };
    items: { productSku: string; qty: number }[];
  };
  response: {
    orderRef?: string | null;
    productSku?: string;
    categoryCode?: string;
    uom?: string;
    qty?: number;
    loadMt?: number | null;
    sourceAddress?: { supplierCode?: string; supplierName?: string; warehouseCode?: string; addressLine1?: string; city?: string; district?: string; state?: string; pincode?: string } | null;
    destAddress?: { addressLine1?: string; city?: string; district?: string; state?: string; pincode?: string } | null;
    distanceKm?: number;
    sameAddress?: boolean;
    currency?: string;
    provider?: string;
    providerName?: string;
    totalCharges?: number;
    options?: ShippingOption[];
  } | { totalCharges: number; currency: string; items: unknown[]; message: string };
}

export async function getQuoteShippingEstimate(quoteId: string): Promise<ShippingEstimate> {
  const { data } = await client.get<Envelope<ShippingEstimate>>(`/quote-shipping/${quoteId}`);
  if (data.error) throw new Error(data.msg || 'Failed to load shipping estimate');
  return data.result;
}

// Upsert the delivery address for a quote — one row per rfq_id (updates when present,
// inserts otherwise). Whitelisted columns only.
export async function saveQuoteAddress(quoteId: string, patch: Record<string, unknown>): Promise<{ id: number }> {
  const { data } = await client.put<Envelope<{ id: number }>>(`/quote-shipping/${quoteId}/address`, patch);
  if (data.error) throw new Error(data.msg || 'Failed to save address');
  return data.result;
}
