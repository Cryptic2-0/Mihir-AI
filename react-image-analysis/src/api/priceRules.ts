import client from '@/api/client';
import type { Rule, Basis, Target, Unit, ScopeLevel, GeoLevel, Channel, ConditionOp, FeeTarget } from '@/api/pricing';

export interface RuleSet {
  id: number;
  lob: string;
  channel: Channel;
  // Null on B2B combined sets; the specific fee for B2C. Each fee_target versions
  // independently — Platform Fee at v3 LIVE while Market Fee at v7 LIVE is normal.
  fee_target: FeeTarget | null;
  version: number;
  status: 'DRAFT' | 'PUBLISHED' | 'ARCHIVED';
  is_current: number;
  name: string | null;
  note: string | null;
  parent_set_id: number | null;
  published_by: string | null;
  published_at: string | null;
  created_at: string;
}

export interface RuleInput {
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

interface Envelope<T> { error: boolean; result: T; msg: string; }
function unwrap<T>(b: Envelope<T>): T { if (b.error) throw new Error(b.msg); return b.result; }

export async function listSets(
  lob: string, channel: Channel = 'B2B', feeTarget: FeeTarget | null = null,
): Promise<RuleSet[]> {
  const params: Record<string, string> = { lob, channel };
  if (feeTarget) params.feeTarget = feeTarget;
  const { data } = await client.get<Envelope<RuleSet[]>>('/pricing/sets', { params });
  return unwrap(data);
}

export async function getOrCreateDraft(
  lob: string, channel: Channel = 'B2B', feeTarget: FeeTarget | null = null,
): Promise<{ set: RuleSet; created: boolean }> {
  const body: Record<string, unknown> = { lob, channel };
  if (feeTarget) body.feeTarget = feeTarget;
  const { data } = await client.post<Envelope<{ set: RuleSet; created: boolean }>>('/pricing/sets/draft', body);
  return unwrap(data);
}

export async function discardDraft(setId: number): Promise<void> {
  await client.delete(`/pricing/sets/${setId}`);
}

export async function publishSet(setId: number): Promise<RuleSet> {
  const { data } = await client.post<Envelope<RuleSet>>(`/pricing/sets/${setId}/publish`, {});
  return unwrap(data);
}

// Addressed by set id, not version: versions restart per LOB, so a bare version number
// no longer identifies one set.
export async function rollbackSet(setId: number): Promise<RuleSet> {
  const { data } = await client.post<Envelope<RuleSet>>(`/pricing/sets/${setId}/rollback`, {});
  return unwrap(data);
}

/**
 * Copy an earlier version's rules into the working draft — REPLACE swaps them, MERGE overlays
 * them (source wins per scope, draft-only rules survive).
 * The draft is already seeded from the published set when created; this is the way to
 * re-copy after editing, or to start from a version other than the current one.
 */
export async function copyRulesFrom(
  targetSetId: number, sourceSetId: number, mode: 'REPLACE' | 'MERGE' = 'REPLACE',
): Promise<{ copied: number; from: RuleSet }> {
  const { data } = await client.post<Envelope<{ copied: number; from: RuleSet }>>(
    `/pricing/sets/${targetSetId}/copy-from`, { sourceSetId, mode },
  );
  return unwrap(data);
}

export async function listRules(setId: number): Promise<Rule[]> {
  const { data } = await client.get<Envelope<Rule[]>>(`/pricing/sets/${setId}/rules`);
  return unwrap(data);
}

export async function addRule(setId: number, input: RuleInput): Promise<Rule> {
  const { data } = await client.post<Envelope<Rule>>(`/pricing/sets/${setId}/rules`, input);
  return unwrap(data);
}

export async function updateRule(ruleId: number, input: RuleInput): Promise<Rule> {
  const { data } = await client.put<Envelope<Rule>>(`/pricing/rules/${ruleId}`, input);
  return unwrap(data);
}

export async function deleteRule(ruleId: number): Promise<void> {
  await client.delete(`/pricing/rules/${ruleId}`);
}
