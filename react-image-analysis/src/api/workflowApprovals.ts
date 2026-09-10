import client from './client';

export interface WorkflowApprovalItem {
  id: string;
  ticketNumber: string;
  organizationId: string;
  serviceId: string;
  moduleId: string;
  taskId: string;
  status: 'PENDING_APPROVAL' | 'APPROVED' | 'REJECTED' | 'CANCELLED';
  currentLevel: number;
  totalLevels: number;
  entityType: string;
  entityId?: string;
  targetId?: string;
  payloadJson: any;
  requestedBy: string;
  requestedByRole: string;
  createdAt: string;
  currentRequiredRole: string;
  currentApprovalRule: string;
}

export interface WorkflowStep {
  id: string;
  requestId: string;
  level: number;
  roleCode: string;
  approverEmail?: string;
  approvalRule: 'ANY_ONE' | 'ALL';
  tatHours: number;
  status: 'PENDING' | 'IN_PROGRESS' | 'APPROVED' | 'REJECTED' | 'SKIPPED';
  approvedBy?: Array<{
    userId: string;
    role: string;
    approvedAt: string;
    comment?: string;
  }>;
  completedAt?: any;
  createdAt?: any;
  updatedAt?: any;
}

export interface WorkflowHistory {
  id: string;
  requestId: string;
  stepId?: string;
  level: number;
  action: string;
  performedBy: string;
  performerRole: string;
  comments?: string;
  createdAt: string;
}

/**
 * Fetch pending approvals for unapproved catalogue / generic workflows.
 */
export async function listPendingWorkflowApprovals(params?: {
  roleCode?: string;
  userEmail?: string;
  organizationId?: string;
  serviceId?: string;
  statusFilter?: 'PENDING' | 'APPROVED' | 'ALL';
  page?: number;
  limit?: number;
}): Promise<{ items: WorkflowApprovalItem[]; total: number }> {
  try {
    const res = await client.get('/v1/approvals/pending', { params });
    const data = res.data?.result || res.data;
    return {
      items: data?.data || data?.items || (Array.isArray(data) ? data : []),
      total: data?.meta?.total || data?.total || (Array.isArray(data) ? data.length : 0),
    };
  } catch (err) {
    console.error('Error fetching pending workflow approvals:', err);
    return {
      items: [],
      total: 0,
    };
  }
}

/**
 * Fetch detailed approval request with all steps and history audit trail.
 */
export async function getWorkflowApprovalDetail(id: string): Promise<{
  request: WorkflowApprovalItem;
  steps: WorkflowStep[];
  history: WorkflowHistory[];
}> {
  const res = await client.get(`/v1/approvals/requests/${id}`);
  return res.data?.result || res.data;
}

/**
 * Fetch all workflow approval audit details for a specific entity (e.g. dealer_code, supplier_code, product_code).
 */
export async function getEntityWorkflowApprovalHistory(entityId: string): Promise<Array<{
  request: WorkflowApprovalItem;
  steps: WorkflowStep[];
  history: WorkflowHistory[];
}>> {
  try {
    if (!entityId || !entityId.trim()) return [];
    const res = await client.get(`/v1/approvals/entity/${encodeURIComponent(entityId.trim())}`);
    const data = res.data?.result || res.data;
    return Array.isArray(data) ? data : [];
  } catch (err) {
    console.error('Error fetching entity workflow history:', err);
    return [];
  }
}

/**
 * Submit Approve or Reject decision for a ticket level.
 * Performer identity (role, email, name) is extracted from the CAS token server-side.
 */
export async function processWorkflowAction(
  requestId: string,
  action: 'APPROVE' | 'REJECT',
  comments?: string,
): Promise<any> {
  const res = await client.post(`/v1/approvals/requests/${requestId}/action`, {
    action,
    comments,
  });
  return res.data?.result || res.data;
}
