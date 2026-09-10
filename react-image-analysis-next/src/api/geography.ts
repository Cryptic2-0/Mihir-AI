import client from '@/api/client';

export interface StateItem {
  name: string;
  code: string;
}

// district/city use numeric `id` PKs (only state & pincode are code-keyed);
// district.state_id holds the state CODE, city.district_id holds the district id.
export interface DistrictItem {
  id: number;
  name: string;
  state_id: string;
  state_name?: string;
  state_code?: string;
}

export interface CityItem {
  id: number;
  name: string;
  district_id: number;
  state_id: string;
  state_name: string;
  state_code: string;
}

export interface RoleItem {
  key: string;
  name: string;
  ranking: number;
}

export interface StatusOptionItem {
  code: string;
  label: string;
  color: string;
  description: string;
}

export interface CsvUploadRecord {
  code: string;
  state_id: string;
  district_id: string;
  city_id: string;
  is_active: number;
  state_name?: string;
  district_name?: string;
  city_name?: string;
}

export interface CsvUploadResult {
  success: boolean;
  filename: string;
  totalParsed: number;
  validCount: number;
  duplicateCount: number;
  pincodes: string[];
  records: CsvUploadRecord[];
  invalidPincodes: Array<{ value: string; line: number; reason: string }>;
  summary: string;
}

export interface OrgEmployeeNode {
  id: number;
  name: string;
  sap_id: string;
  username: string;
  department_key: string | null;
  mobile: string | null;
  email: string | null;
  manager_id: number | null;
  manager_name: string | null;
  role_name: string | null;
  role_key: string | null;
  is_active: number;
  reports?: OrgEmployeeNode[];
  totalReportCount?: number;
}

export interface OrgHierarchyResult {
  target: OrgEmployeeNode | null;
  upstreamChain: OrgEmployeeNode[];
  downstreamTree: OrgEmployeeNode[];
  allEmployees: OrgEmployeeNode[];
  fullCompanyTree?: OrgEmployeeNode[];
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

/**
 * Fetch list of all active states from database
 */
export async function getGeographyStates(): Promise<StateItem[]> {
  const { data } = await client.get<Envelope<StateItem[]>>('/geography/states');
  return unwrap(data);
}

/**
 * Fetch list of districts from database, filtered by state name or state ID
 */
export async function getGeographyDistricts(stateFilter?: string | number): Promise<DistrictItem[]> {
  const params: Record<string, string | number> = {};
  if (stateFilter !== undefined && stateFilter !== '' && stateFilter !== null) {
    // stateFilter is either a state code (e.g. "AP") or a state name — the backend
    // matches either against state_id/name/code, so always send it as state_id.
    params.state_id = stateFilter;
  }
  const { data } = await client.get<Envelope<DistrictItem[]>>('/geography/districts', { params });
  return unwrap(data);
}

/**
 * Fetch list of cities from database, optionally filtered by state name or state ID
 */
export async function getGeographyCities(stateFilter?: string | number): Promise<CityItem[]> {
  const params: Record<string, string | number> = {};
  if (stateFilter !== undefined && stateFilter !== '' && stateFilter !== null) {
    params.state_id = stateFilter;
  }
  const { data } = await client.get<Envelope<CityItem[]>>('/geography/cities', { params });
  return unwrap(data);
}

/**
 * Fetch list of all roles from database
 */
export async function getGeographyRoles(): Promise<RoleItem[]> {
  const { data } = await client.get<Envelope<RoleItem[]>>('/geography/roles');
  return unwrap(data);
}

export interface PincodeItem {
  code: string;
  state_id: string;
  district_id: string;
  city_id: string;
  district_name: string;
  city_name: string;
}

// List pincodes scoped to a state (and optionally a district). The pincode table is
// all-India, so a state must be chosen first — this keeps the picker query small.
export async function getGeographyPincodes(
  stateFilter: string | number,
  districtFilter?: string | number,
): Promise<PincodeItem[]> {
  if (stateFilter === undefined || stateFilter === '' || stateFilter === null) return [];
  const params: Record<string, string | number> = { state_id: stateFilter };
  if (districtFilter !== undefined && districtFilter !== '' && districtFilter !== null) {
    params.district_id = districtFilter;
  }
  const { data } = await client.get<Envelope<PincodeItem[]>>('/geography/pincodes', { params });
  return unwrap(data);
}

export interface PincodeGeo {
  code: string;
  state_id: string;
  state_name: string;
  district_id: string;
  district_name: string;
  city_id: string;
  city_name: string;
}

// Resolve a pincode's full geography (state/district/city) from its code. Used by the
// dealer-address editor to show state + district for the chosen pincode.
export async function getPincodeGeo(code: string | number): Promise<PincodeGeo | null> {
  const { data } = await client.get<Envelope<PincodeGeo | null>>(`/geography/pincodes/${code}`);
  return unwrap(data);
}

/**
 * Fetch generic list of master entity statuses from backend API
 */
export async function getGeographyStatuses(): Promise<StatusOptionItem[]> {
  const { data } = await client.get<Envelope<StatusOptionItem[]>>('/geography/statuses');
  return unwrap(data);
}

/**
 * Fetch organizational reporting hierarchy for target employee or root
 */
export async function getOrgHierarchy(
  employeeId?: string | number,
  scope?: 'console' | 'field' | 'all',
): Promise<OrgHierarchyResult> {
  const params: Record<string, string | number> = {};
  if (employeeId) params.employee_id = employeeId;
  if (scope && scope !== 'all') params.scope = scope;
  const { data } = await client.get<Envelope<OrgHierarchyResult>>('/geography/org-hierarchy', { params });
  return unwrap(data);
}

/**
 * Send CSV file content to backend API for parsing, validation, and error tracking
 */
export async function uploadPincodesCsv(csvText: string, filename?: string): Promise<CsvUploadResult> {
  const { data } = await client.post<Envelope<CsvUploadResult>>('/geography/pincodes/upload', {
    csvText,
    filename: filename || 'uploaded_pincodes.csv',
  });
  return unwrap(data);
}

/**
 * Trigger download of sample CSV template via backend API endpoint
 */
export async function downloadSamplePincodesCsvApi(): Promise<void> {
  const response = await client.get('/geography/pincodes/sample-csv', {
    responseType: 'blob',
  });
  const url = URL.createObjectURL(new Blob([response.data], { type: 'text/csv' }));
  const link = document.createElement('a');
  link.href = url;
  link.setAttribute('download', 'sample_serviceable_pincodes.csv');
  document.body.appendChild(link);
  link.click();
  document.body.removeChild(link);
  URL.revokeObjectURL(url);
}
