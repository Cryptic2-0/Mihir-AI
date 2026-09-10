import client from '@/api/client';

interface Envelope<T> { error: boolean; result: T; msg: string; }
function unwrap<T>(body: Envelope<T>): T {
  if (body.error) throw new Error(body.msg);
  return body.result;
}

// ─── Shared types ────────────────────────────────────────────────────────────

export type RequisitionStage = 'Draft' | 'Deleted' | 'Completed';
export type RequestedFrom = 'Auto' | 'LBT' | 'SELF' | 'FE';

export type ItemStatus =
  | 'SUBMITTED'
  | 'ASSIGNED'
  | 'SPACE_VERIFIED'
  | 'SPACE_INSUFFICIENT'
  | 'PO_GENERATED'
  | 'INSTALLATION_COMPLETED'
  | 'IMAGES_UPLOADED'
  | 'APPROVED'
  | 'REJECTED'
  | 'PAYMENT_INITIATED'
  | 'PAYMENT_COMPLETED';

export type PaymentStatus = 'NOT_INITIATED' | 'INITIATED' | 'COMPLETED';
export type ImageType =
  | 'SPACE_AVAILABILITY_CONFIRMED'
  | 'BRANDING_INSTALLATION_VERIFIED'
  | 'BRANDING_INSTALLATION_COMPLETED';
export type ImageReviewStatus = 'PENDING' | 'APPROVED' | 'REJECTED';

// ─── Entities ────────────────────────────────────────────────────────────────

export interface BrandingRequisition {
  id: number;
  requisition_no: string;
  dealer_id: number;
  dealer_code: string;
  dealer_firm_name?: string;
  business_line_code: string;
  requested_by_user_id: number;
  requested_by_user_code: string;
  requested_by_name?: string;
  requested_at: string;
  requested_from: RequestedFrom;
  remarks: string | null;
  stage: RequisitionStage;
  pr_no: string | null;
  pr_date: string | null;
  pr_remarks: string | null;
  display_period: string | null;
  width: number | null;
  height: number | null;
  area_sqft: number | null;
  is_active: boolean;
  item_count?: number;
}

export interface BrandingRequisitionItem {
  id: number;
  requisition_id: number;
  cat_subcat_media_mapping_id: number;
  branding_type_name?: string;
  category_name?: string;
  subcategory_name?: string;
  requisition_type_name?: string;
  height_ft: number | null;
  width_ft: number | null;
  remarks: string | null;
  status: ItemStatus;
  assigned_vendor_code: string | null;
  assigned_vendor_name?: string | null;
  assigned_by_user_code: string | null;
  assigned_at: string | null;
  space_available: boolean | null;
  space_verified_by_user_code: string | null;
  space_verified_at: string | null;
  space_verification_note: string | null;
  installation_completed_at: string | null;
  reviewed_by_user_code: string | null;
  reviewed_at: string | null;
  review_note: string | null;
  payment_status: PaymentStatus;
}

export interface StatusHistory {
  id: number;
  requisition_item_id: number;
  from_status: ItemStatus | null;
  to_status: ItemStatus;
  changed_by_user_code: string;
  note: string | null;
  changed_at: string;
}

export interface RequisitionImage {
  id: number;
  requisition_id: number;
  requisition_item_id: number | null;
  image_url: string;
  image_type: ImageType;
  uploaded_by_user_code: string;
  uploaded_at: string;
  review_status: ImageReviewStatus;
  reviewed_by_user_code: string | null;
  reviewed_at: string | null;
  review_note: string | null;
}

export interface CatSubcatMediaMapping {
  id: number;
  business_line_code: string;
  branding_type_id: number;
  branding_type_name?: string;
  category_id: number;
  category_name?: string;
  subcategory_id: number;
  subcategory_name?: string;
  requisition_type_id: number;
  requisition_type_name?: string;
  status: string;
  is_active: boolean;
}

export interface VendorOption { code: string; name: string; }
export interface DealerOption { id: number; dealer_code: string; firm_name: string; }
export interface LobOption { line_code: string; line_name: string; }

// ─── List / detail ───────────────────────────────────────────────────────────

export interface ListParams {
  page?: number;
  pageSize?: number;
  stage?: string;
  business_line_code?: string;
  date_from?: string;
  date_to?: string;
}

export interface ListResult<T> { rows: T[]; total: number; }

export async function listRequisitions(params: ListParams): Promise<ListResult<BrandingRequisition>> {
  const { data } = await client.get<Envelope<ListResult<BrandingRequisition>>>('/branding/requisitions', { params });
  return unwrap(data);
}

export async function getRequisition(id: number): Promise<{
  requisition: BrandingRequisition;
  items: BrandingRequisitionItem[];
  images: RequisitionImage[];
}> {
  const { data } = await client.get<Envelope<{ requisition: BrandingRequisition; items: BrandingRequisitionItem[]; images: RequisitionImage[] }>>(`/branding/requisitions/${id}`);
  return unwrap(data);
}

export async function getItemHistory(itemId: number): Promise<StatusHistory[]> {
  const { data } = await client.get<Envelope<StatusHistory[]>>(`/branding/requisition-items/${itemId}/history`);
  return unwrap(data);
}

// ─── Create requisition ───────────────────────────────────────────────────────

export interface CreateRequisitionPayload {
  dealer_id: number;
  dealer_code: string;
  business_line_code: string;
  requested_from: RequestedFrom;
  remarks?: string;
  display_period?: string;
  width?: number;
  height?: number;
  items: {
    cat_subcat_media_mapping_id: number;
    height_ft?: number;
    width_ft?: number;
    remarks?: string;
  }[];
}

export async function createRequisition(payload: CreateRequisitionPayload): Promise<BrandingRequisition> {
  const { data } = await client.post<Envelope<BrandingRequisition>>('/branding/requisitions', payload);
  return unwrap(data);
}

// ─── Item status actions ──────────────────────────────────────────────────────

export async function assignVendor(itemId: number, vendorCode: string): Promise<void> {
  const { data } = await client.post<Envelope<null>>(`/branding/requisition-items/${itemId}/assign`, { vendorCode });
  unwrap(data);
}

export async function verifySpace(itemId: number, spaceAvailable: boolean, note?: string): Promise<void> {
  const { data } = await client.post<Envelope<null>>(`/branding/requisition-items/${itemId}/verify-space`, { spaceAvailable, note });
  unwrap(data);
}

export async function generatePO(itemId: number): Promise<void> {
  const { data } = await client.post<Envelope<null>>(`/branding/requisition-items/${itemId}/generate-po`, {});
  unwrap(data);
}

export async function markInstallationComplete(itemId: number): Promise<void> {
  const { data } = await client.post<Envelope<null>>(`/branding/requisition-items/${itemId}/installation-complete`, {});
  unwrap(data);
}

export async function reviewItem(itemId: number, decision: 'APPROVED' | 'REJECTED', note?: string): Promise<void> {
  const { data } = await client.post<Envelope<null>>(`/branding/requisition-items/${itemId}/review`, { decision, note });
  unwrap(data);
}

export async function initiatePayment(itemId: number): Promise<void> {
  const { data } = await client.post<Envelope<null>>(`/branding/requisition-items/${itemId}/initiate-payment`, {});
  unwrap(data);
}

export async function completePayment(itemId: number): Promise<void> {
  const { data } = await client.post<Envelope<null>>(`/branding/requisition-items/${itemId}/complete-payment`, {});
  unwrap(data);
}

export async function uploadItemImage(itemId: number, requisitionId: number, imageUrl: string, imageType: ImageType): Promise<void> {
  const { data } = await client.post<Envelope<null>>(`/branding/requisition-items/${itemId}/images`, { requisitionId, imageUrl, imageType });
  unwrap(data);
}

// ─── Lookup helpers ───────────────────────────────────────────────────────────

export async function getCatSubcatMappings(params: { business_line_code?: string }): Promise<CatSubcatMediaMapping[]> {
  const { data } = await client.get<Envelope<CatSubcatMediaMapping[]>>('/branding/mappings', { params });
  return unwrap(data);
}

export async function getBrandingVendors(): Promise<VendorOption[]> {
  const { data } = await client.get<Envelope<VendorOption[]>>('/branding/vendors');
  return unwrap(data);
}

export async function getBrandingDealers(): Promise<DealerOption[]> {
  const { data } = await client.get<Envelope<DealerOption[]>>('/branding/dealers');
  return unwrap(data);
}

export async function getBrandingLobs(): Promise<LobOption[]> {
  const { data } = await client.get<Envelope<LobOption[]>>('/branding/lobs');
  return unwrap(data);
}
