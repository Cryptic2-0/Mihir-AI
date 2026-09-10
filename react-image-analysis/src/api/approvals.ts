import client from '@/api/client';

// Client for the generic approval platform (/console-api/approvals, /console-api/workflows).
// Nothing here is module-specific: the same calls serve Sales Order, Purchase Order,
// Shipment Order and anything added later.

export type RequestStatus =
  | 'DRAFT' | 'PENDING_APPROVAL' | 'APPROVED' | 'REJECTED' | 'SENT_BACK' | 'CANCELLED';
export type StepStatus = 'PENDING' | 'IN_PROGRESS' | 'APPROVED' | 'REJECTED' | 'SKIPPED';
export type ApprovalRule = 'ANY' | 'ALL';
export type Operation = 'CREATE' | 'UPDATE' | 'DELETE';

export interface ApprovalRequest {
  id: string;
  ticketNumber: string;
  organizationId: string;
  serviceId: string;
  moduleId: string;
  taskId: string;
  operation: Operation;
  configId: string | null;
  configVersion: number | null;
  status: RequestStatus;
  currentLevel: number;
  totalLevels: number;
  entityType: string;
  entityId: string;
  payloadBeforeJson: string | null;
  payloadAfterJson: string | null;
  evaluationJson: string | null;
  requestedBy: string;
  requestedByRole: string;
  createdAt: string;
  updatedAt: string;
  completedAt: string | null;
  /** Added by the API for display. */
  entityLabel?: string;
}

export interface ApprovalStep {
  id: string;
  requestId: string;
  level: number;
  roleCode: string;
  approvalRule: ApprovalRule;
  approverEmail: string | null;
  tatHours: number;
  status: StepStatus;
  approvedByJson: string | null;
  completedAt: string | null;
  decidedAt: string | null;
}

export interface ApprovalHistoryEntry {
  id: string;
  requestId: string;
  stepId: string | null;
  level: number;
  action: string;
  performedBy: string;
  performerRole: string;
  comments: string | null;
  createdAt: string;
}

/** Why the ladder looks the way it does — rendered on the detail screen for audit. */
export interface EvaluationTrace {
  matched: string;
  facts: Record<string, unknown>;
  included: { level: number; roles: string[]; reason: string }[];
  skipped: { roles: string[]; reason: string }[];
}

export interface ApprovalDetail {
  request: ApprovalRequest;
  steps: ApprovalStep[];
  history: ApprovalHistoryEntry[];
  evaluation: EvaluationTrace | null;
  entityLabel: string;
  /** Server's verdict on whether THIS viewer may act. The backend re-checks on every action. */
  canAct: boolean;
  canResubmit: boolean;
  /** The requester may withdraw a request that has not been decided yet. */
  canCancel: boolean;
}

export interface StepApprover {
  userId: string;
  role: string;
  approvedAt: string;
  comment?: string;
}

interface Envelope<T> { error: boolean; result: T; msg: string }
const unwrap = <T>(body: Envelope<T>): T => {
  if (body.error) throw new Error(body.msg);
  return body.result;
};

export interface InboxQuery {
  /** mine = awaiting my roles · raised = I submitted · all = everything in my org. */
  scope?: 'mine' | 'raised' | 'all';
  status?: RequestStatus | 'ALL';
  serviceId?: string; moduleId?: string; taskId?: string;
  entityType?: string; entityId?: string; requestedBy?: string;
  currentLevel?: number; dateFrom?: string; dateTo?: string;
  page?: number; pageSize?: number;
}

export interface InboxResult {
  rows: ApprovalRequest[];
  total: number;
  page: number;
  pageSize: number;
}

export async function listApprovals(q: InboxQuery = {}): Promise<InboxResult> {
  const { data } = await client.get<Envelope<InboxResult>>('/approvals', { params: q });
  return unwrap(data);
}

export async function getApproval(id: string): Promise<ApprovalDetail> {
  const { data } = await client.get<Envelope<ApprovalDetail>>(`/approvals/${id}`);
  return unwrap(data);
}

export interface SubmitInput {
  entityType: string;
  entityId: string;
  serviceId: string;
  moduleId: string;
  taskId: string;
  operation?: Operation;
  payloadBefore?: unknown;
  payloadAfter?: unknown;
  idempotencyKey?: string;
}

/** The one call a business module makes. No approval logic lives in the module. */
export async function submitForApproval(input: SubmitInput): Promise<ApprovalDetail> {
  const { data } = await client.post<Envelope<ApprovalDetail>>('/approvals', input);
  return unwrap(data);
}

const act = async (id: string, action: string, body: unknown): Promise<ApprovalDetail> => {
  const { data } = await client.post<Envelope<ApprovalDetail>>(`/approvals/${id}/${action}`, body);
  return unwrap(data);
};

export const approveRequest = (id: string, comment?: string) => act(id, 'approve', { comment });
export const rejectRequest = (id: string, reason: string) => act(id, 'reject', { reason });
export const sendBackRequest = (id: string, reason: string) => act(id, 'send-back', { reason });
export const resubmitRequest = (id: string, payloadAfter?: unknown, comment?: string) =>
  act(id, 'resubmit', { payloadAfter, comment });
export const cancelRequest = (id: string, reason?: string) => act(id, 'cancel', { reason });

// ─── per-entity ───────────────────────────────────────────────────────────────────────
export interface EntityApprovalStatus {
  pending: boolean;
  requestId?: string;
  ticketNumber?: string;
  status?: RequestStatus;
  currentLevel?: number;
  totalLevels?: number;
  currentRole?: string | null;
}

export async function getEntityApprovalStatus(entityType: string, entityId: string): Promise<EntityApprovalStatus> {
  const { data } = await client.get<Envelope<EntityApprovalStatus>>(
    `/approvals/entity/${encodeURIComponent(entityType)}/${encodeURIComponent(entityId)}/status`,
  );
  return unwrap(data);
}

export interface EntityApprovalTrail {
  request: ApprovalRequest;
  steps: ApprovalStep[];
  history: ApprovalHistoryEntry[];
}

export async function getEntityApprovalHistory(entityType: string, entityId: string): Promise<EntityApprovalTrail[]> {
  const { data } = await client.get<Envelope<EntityApprovalTrail[]>>(
    `/approvals/entity/${encodeURIComponent(entityType)}/${encodeURIComponent(entityId)}/history`,
  );
  return unwrap(data);
}

/**
 * One call for many entities — a parent screen (the Sales Order tree) decorates every child
 * with a pending badge without issuing one request per row. Keyed "ENTITY_TYPE:entityId".
 */
export async function bulkApprovalStatus(
  entities: { entityType: string; entityId: string }[],
): Promise<Record<string, EntityApprovalStatus>> {
  if (!entities.length) return {};
  const { data } = await client.post<Envelope<Record<string, EntityApprovalStatus>>>(
    '/approvals/status/bulk', { entities },
  );
  return unwrap(data);
}

// ─── workflow admin ───────────────────────────────────────────────────────────────────
export type ConfigStatus = 'DRAFT' | 'PUBLISHED' | 'ARCHIVED';

export interface WorkflowStepConfig {
  level: number;
  roles: string[];
  rule: ApprovalRule;
  tatHours: number;
  title?: string;
  approverEmail?: string | null;
}

// A step's `approverEmail` pins the level to named people on top of the role match: the
// engine (approvals/engine.ts canActOnStep) splits it on comma/semicolon and compares
// case-insensitively against the actor's email. These two mirror that exactly, so what the
// editor writes is what the engine will accept.
export const parseApproverEmails = (raw?: string | null): string[] =>
  (raw ?? '').split(/[,;]/).map((e) => e.trim()).filter(Boolean);

export const serializeApproverEmails = (list: string[]): string | null =>
  list.length ? list.join(', ') : null;

export type ConditionOperator = '<' | '<=' | '>' | '>=' | '=' | '!=' | 'in' | 'not_in';

export interface ConditionPredicate {
  field: string;
  op: ConditionOperator;
  value: unknown;
}

export interface ConditionBranch {
  when: { all?: ConditionPredicate[]; any?: ConditionPredicate[] };
  steps: WorkflowStepConfig[];
  label?: string;
}

export interface ConditionsConfig {
  branches: ConditionBranch[];
  else?: { steps: WorkflowStepConfig[]; label?: string };
}

export interface WorkflowConfig {
  id: string;
  organizationId: string;
  serviceId: string;
  moduleId: string;
  taskId: string;
  hierarchyJson: string | null;
  conditionsJson: string | null;
  status: ConfigStatus;
  version: number;
  createdBy: string | null;
  createdAt: string;
  updatedBy: string | null;
  updatedAt: string | null;
  publishedAt: string | null;
}

/** Configs arrive with JSON columns as strings; parse defensively for the editor. */
export function parseHierarchy(cfg: WorkflowConfig): { rule?: ApprovalRule; levels: WorkflowStepConfig[] } {
  try {
    const h = cfg.hierarchyJson ? JSON.parse(cfg.hierarchyJson) : null;
    return h && Array.isArray(h.levels) ? h : { levels: [] };
  } catch {
    return { levels: [] };
  }
}

export function parseConditions(cfg: WorkflowConfig): ConditionsConfig | null {
  try {
    const c = cfg.conditionsJson ? JSON.parse(cfg.conditionsJson) : null;
    return c && Array.isArray(c.branches) ? c : null;
  } catch {
    return null;
  }
}

export async function listWorkflows(params: {
  serviceId?: string; moduleId?: string; taskId?: string; status?: ConfigStatus;
} = {}): Promise<WorkflowConfig[]> {
  const { data } = await client.get<Envelope<WorkflowConfig[]>>('/workflows', { params });
  return unwrap(data);
}

export async function getWorkflow(id: string): Promise<WorkflowConfig> {
  const { data } = await client.get<Envelope<WorkflowConfig>>(`/workflows/${id}`);
  return unwrap(data);
}

/** Save a task's workflow — creates it the first time, updates it after. */
export async function saveWorkflow(input: {
  serviceId: string; moduleId: string; taskId: string;
  hierarchyJson?: unknown; conditionsJson?: unknown;
}): Promise<WorkflowConfig> {
  const { data } = await client.post<Envelope<WorkflowConfig>>('/workflows', input);
  return unwrap(data);
}
