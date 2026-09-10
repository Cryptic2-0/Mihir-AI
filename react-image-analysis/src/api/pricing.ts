import client from '@/api/client';

// Pricing engine API. Each LOB has its own self-contained rule set, so LOB is not a
// scope level — it picks WHICH set to price against. Within a set, rules resolve
// most-specific-wins across CENTRAL → CATEGORY → BRAND → PRODUCT → VARIANT per part; the
// engine applies a gross-up on the selling price (add-on → ÷(1−Σmargin)). Discount is NOT a
// pricing-rule part: it belongs to the supplier price record and is netted off the cost server-side.

export type Basis = 'PERCENT' | 'ABSOLUTE';
export type Unit = 'PER_UNIT' | 'PER_LINE' | 'PER_ORDER';
export type Target = 'MARGIN' | 'CREDIT' | 'NEGOTIATION' | 'ADDON' | 'PLATFORM_MARGIN' | 'STATE_MARGIN' | 'DISTRICT_MARGIN' | 'PLATFORM_FEE' | 'MARKET_FEE';
// Fee-shaped targets — no product scope, same geo + order-threshold shape. Every place
// that special-cases PLATFORM_FEE must also handle MARKET_FEE. Narrow tuple type (not
// just `Target[]`) so iterating it preserves the element type — the fee-preview panel
// takes a `'PLATFORM_FEE' | 'MARKET_FEE'` prop.
export type FeeTarget = 'PLATFORM_FEE' | 'MARKET_FEE';
export const FEE_TARGETS: readonly FeeTarget[] = ['PLATFORM_FEE', 'MARKET_FEE'] as const;
// Type-guard sibling of `FEE_TARGETS.includes(t)` — a plain includes on a narrow-typed
// array won't accept a wider Target, so this call site is the safe way to ask "is this
// target one of the fee shapes?" and narrow `t` in the callsite.
export function isFeeTarget(t: Target): t is FeeTarget {
  return t === 'PLATFORM_FEE' || t === 'MARKET_FEE';
}
export type MarginPart = 'MARGIN' | 'CREDIT' | 'NEGOTIATION';
export type GeoTarget = 'PLATFORM_MARGIN' | 'STATE_MARGIN' | 'DISTRICT_MARGIN';
export type ScopeLevel = 'CENTRAL' | 'CATEGORY' | 'BRAND' | 'PRODUCT' | 'VARIANT';
export type GeoLevel = 'ALL' | 'STATE' | 'DISTRICT';
export type Channel = 'B2B' | 'B2C';
export type ConditionOp = 'AND' | 'OR';

export const MARGIN_PARTS: MarginPart[] = ['MARGIN', 'CREDIT', 'NEGOTIATION'];
export const TARGETS: Target[] = ['MARGIN', 'CREDIT', 'NEGOTIATION', 'ADDON'];
export const GEO_TARGETS: GeoTarget[] = ['PLATFORM_MARGIN', 'STATE_MARGIN', 'DISTRICT_MARGIN'];
export const ALL_TARGETS: Target[] = [...TARGETS, ...GEO_TARGETS, ...FEE_TARGETS];
export const SCOPE_LEVELS: ScopeLevel[] = ['CENTRAL', 'CATEGORY', 'BRAND', 'PRODUCT', 'VARIANT'];
export const TARGET_LABEL: Record<Target, string> = {
  MARGIN: 'Margin', CREDIT: 'Credit', NEGOTIATION: 'Negotiation', ADDON: 'Add-on',
  PLATFORM_MARGIN: 'Platform Margin', STATE_MARGIN: 'State Margin', DISTRICT_MARGIN: 'District Margin',
  PLATFORM_FEE: 'Platform Fee', MARKET_FEE: 'Market Fee',
};
export const SCOPE_LABEL: Record<ScopeLevel, string> = {
  CENTRAL: 'Central', CATEGORY: 'Category', BRAND: 'Brand', PRODUCT: 'Product', VARIANT: 'Variant',
};

export interface Rule {
  id?: number | string;
  name?: string;
  target: Target;
  scopeLevel: ScopeLevel;
  scopeValue?: string | null;
  geoLevel?: GeoLevel;
  geoValue?: string | null;
  minOrderAmount?: number | null;
  conditionOp?: ConditionOp;
  basis: Basis;
  value: number;
  unit?: Unit;
  currency?: string;
  priority?: number;
  isActive?: boolean;
}

export interface PricingContext {
  // Selects the rule set to price against — never matched against an individual rule.
  lob: string;
  sku?: string;
  category?: string;
  brand?: string;
  product?: string;
  baseCost?: number;
  qty?: number;
  /**
   * Which district's supplier cost produced baseCost. Echoed for display — never matched
   * against a rule. Distinct from the geo-margin district, which is keyed by NAME.
   */
  districtId?: number;
}

export interface BreakdownStep {
  key: 'BASE' | 'ADDON' | 'COST_BASE' | 'MARGIN' | 'CREDIT' | 'NEGOTIATION' | 'GEO_MARGIN' | 'PRICE';
  label: string;
  scopeLevel?: ScopeLevel;
  scopeValue?: string | null;
  geoValue?: string | null;
  basis?: Basis;
  value?: number;
  amount: number;
  runningAfter: number;
}

export interface PriceResult {
  lob: string;
  baseCost?: number;
  costBase?: number;
  price?: number;
  addonAmt: number;
  totalMarginPct: number;
  geoMarginPct: number;
  effectiveMarginPct: number;
  components: Record<MarginPart, number>;
  breakdown: BreakdownStep[];
}

interface Envelope<T> { error: boolean; result: T; msg: string; }
function unwrap<T>(body: Envelope<T>): T {
  if (body.error) throw new Error(body.msg);
  return body.result;
}

// Pure, stateless: give the context (incl. lob + sku attrs) + rules, get the priced result.
export async function calculatePrice(context: PricingContext, rules: Rule[]): Promise<PriceResult> {
  const { data } = await client.post<Envelope<PriceResult>>('/pricing/calculate', { context, rules });
  return unwrap(data);
}

// Resolve one sku against the live rule set for a LOB.
export async function quoteSku(sku: string, lob: string, qty = 1) {
  const { data } = await client.post<Envelope<unknown>>('/pricing/quote', { sku, lob, qty });
  return unwrap(data);
}

// One variant's engine context — its catalogue codes (what rule scopes match on) plus the
// live buy price — without pricing it. The rule editor uses this to preview a real SKU
// against the draft rules it is editing.
export async function getSkuContext(sku: string, lob = '', districtId?: number): Promise<PricingContext> {
  const { data } = await client.post<Envelope<PricingContext>>('/pricing/sku-context', { sku, lob, districtId });
  return unwrap(data);
}

export interface SkuMargin {
  marginPct: number;
  negotiationPct: number;
}

// Batch margin/negotiation % per sku for a LOB (edit-form hints). A caller with no LOB
// context (e.g. the generic edit form) gets an empty result.
export async function resolveBatchMargins(skuCodes: string[], lob?: string): Promise<Record<string, SkuMargin>> {
  if (!skuCodes.length || !lob) return {};
  const { data } = await client.post<Envelope<Record<string, SkuMargin>>>('/pricing/margins', { skuCodes, lob });
  return unwrap(data);
}

// ─── Bulk simulation ─────────────────────────────────────────────────────────
export interface SimulationRow {
  sku: string;
  category: string;
  brand: string;
  product: string;
  supplierCode?: string;
  supplierName?: string;
  supplierStatus?: string;
  supplierActive?: boolean;
  /** Effective cost — the supplier's price already net of their discount. */
  baseCost?: number;
  /** Gross price before the supplier discount. Equals baseCost when there is no discount. */
  listPrice?: number;
  price?: number;
  /** The SUPPLIER's discount (cost provenance), not a pricing-rule output. */
  discountPct: number;
  /** Which price won: a district-specific override, or the supplier's global price. */
  costSource?: 'DISTRICT' | 'SUPPLIER';
  addonAmt: number;
  totalMarginPct: number;
  effectiveMarginPct: number;
  components: Record<MarginPart, number>;
  breakdown: BreakdownStep[];
  livePrice?: number;
  liveMarginPct?: number;
  priceDelta?: number;
  marginDelta?: number;
}

export interface SimulationSummary {
  total: number;
  variants: number;
  suppliers: number;
  priced: number;
  missingCost: number;
  avgMarginPct: number;
  minMarginPct: number;
  maxMarginPct: number;
  changed?: number;
  totalPriceDelta?: number;
}

export interface SimulationResult {
  lob: string;
  source: 'LIVE' | 'DRAFT';
  ruleCount: number;
  liveVersion: number | null;
  summary: SimulationSummary;
  rows: SimulationRow[];
}

/** Price every live variant for a LOB. `compare` contrasts a draft against the live set. */
export async function simulatePricing(input: {
  lob: string;
  source?: 'LIVE' | 'DRAFT';
  compare?: boolean;
  categoryCode?: string;
  brandCode?: string;
  productCode?: string;
  supplierCode?: string;
  districtId?: number;
  limit?: number;
}): Promise<SimulationResult> {
  const { data } = await client.post<Envelope<SimulationResult>>('/pricing/simulate', input);
  return unwrap(data);
}

// ─── District price impact ───────────────────────────────────────────────────
export interface DistrictImpactRow {
  sku: string;
  lob: string;
  /** Effective district cost (district price net of its discount). */
  baseCost: number;
  listPrice: number;
  discountPct: number;
  /** What the book currently answers for this offer (district row, else global) — null when unsaved. */
  oldPrice: number | null;
  /** What the live rules now compute from the district cost. */
  newPrice: number | null;
  delta: number | null;
}
export interface DistrictImpactResult {
  supplierCode: string;
  districtId: number;
  lobs: string[];
  rows: DistrictImpactRow[];
  /** SKUs whose category maps to no LOB — nothing prices them, flagged rather than hidden. */
  unmapped: string[];
}

/** Per-SKU old-vs-new prices after a district-price edit. Read-only; the write is savePriceBook. */
export async function districtPriceImpact(supplierCode: string, districtId: number): Promise<DistrictImpactResult> {
  const { data } = await client.post<Envelope<DistrictImpactResult>>('/pricing/district-price-impact', { supplierCode, districtId });
  return unwrap(data);
}

// ─── Materialised price book ─────────────────────────────────────────────────
export interface PriceBookSaveResult {
  lob: string;
  version: number | null;
  /** Rows now in the current-price table. */
  saved: number;
  skipped: number;
  /** How many prices actually moved — only these are appended to history. */
  changed: number;
}

export interface PriceBookStatus {
  lob: string;
  rows: number;
  version: number | null;
  computedAt: string;
  computedBy: string | null;
}

/**
 * Write a LOB's live prices into the catalogue price book so the app can read them directly.
 * Only the LOB is sent — the server recomputes from the published rules rather than trusting
 * prices from the browser.
 */
export async function savePriceBook(lob: string): Promise<PriceBookSaveResult> {
  const { data } = await client.post<Envelope<PriceBookSaveResult>>('/pricing/price-book', { lob });
  return unwrap(data);
}

export async function getPriceBookStatus(): Promise<PriceBookStatus[]> {
  const { data } = await client.get<Envelope<PriceBookStatus[]>>('/pricing/price-book');
  return unwrap(data);
}
