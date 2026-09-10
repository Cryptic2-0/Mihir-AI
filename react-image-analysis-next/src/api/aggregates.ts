import client from '@/api/client';
import type { DbKey, ListQuery, ListResult } from '@/types';

export interface ChildCollection {
  table: string; fk: string; label: string; labelColumn?: string; children?: ChildCollection[];
  layout?: 'cards' | 'chips' | 'inline' | 'matrix' | 'multiselect'; valueColumn?: string;
  matrix?: { groupBy?: string };
  // Constant column values the server force-writes (e.g. a polymorphic discriminator
  // like user_type). The panel never renders these as inputs.
  fixed?: Record<string, unknown>;
  // Scope an FK picker to rows already in a sibling collection of the aggregate root.
  pickerRestrictToSibling?: {
    column: string;
    siblingCollection: string;
    valueColumn?: string;
    filter?: Record<string, unknown>;
  };
  // Extra computed columns added by the backend (cross-DB lookups etc.).
  extraSelectExprs?: Array<{ alias: string; expr: string }>;
  // Column header label overrides for the collection table.
  columnLabels?: Record<string, string>;
  hiddenColumns?: string[];
  columnOrder?: string[];
  // Columns that span the whole card-form grid row (edit form only). Useful for long
  // text like image URLs so they don't crowd a 3-col layout.
  fullWidthColumns?: string[];
  // Per-column picker overrides — turn a plain varchar into a searchable dropdown sourced
  // from another (db, table). See node-buildyn-crm/src/aggregates/types.ts.
  columnPickers?: Record<string, { db: DbKey; table: string; valueColumn?: string; labelColumn?: string; filter?: string }>;
  // Panel-side required-column override — force the operator to fill these columns even
  // when the DB allows NULL. Mirrors node-buildyn-crm/src/aggregates/types.ts.
  requiredColumns?: string[];
  // Columns the server auto-copies from the parent row on save (see backend
  // ChildCollection.inheritColumns) — the operator never edits them, and the panel
  // surfaces them as read-only chips instead of hidden state.
  inheritColumns?: string[];
  // Whitelist of columns editable on existing rows — all other columns render read-only.
  editableColumns?: string[];
  // Read-only collection — rows render, Add/Remove/edit controls are hidden.
  readonly?: boolean;
  // For a NESTED multiselect: values must be unique across all rows of the named
  // parent-sibling collection (e.g. supplier_warehouse_sku uniquePerParent='supplier_warehouse').
  uniquePerParent?: string;
}
export interface StatusConfig {
  column: string; statusTable: string; historyTable?: string; historyFk?: string; approval?: boolean;
}
export interface IdentityConfig {
  kind: 'employee' | 'dealer' | 'customer';
  usernamePrefix: string;
  // Username is <prefix><firstname>_<id>; nameColumn is where the first name comes from.
  nameColumn?: string;
  nameFallback?: string;
}
export interface Aggregate {
  name: string; db: DbKey; rootTable: string; label: string;
  listColumns: string[]; copyResets: string[]; children: ChildCollection[];
  readonly?: boolean; // operations aggregates (orders/RFQs): view + status only, no CRUD
  noCreate?: boolean; // editable, but new rows come from the owning service (CAS logins)
  identity?: IdentityConfig; // root is a CAS login the console mints on create (dealer/employee)
  settings?: boolean; // render under the Settings nav section (e.g. Console Users)
  hidden?: boolean; // queryable via API but excluded from sidebar nav
  derivedFilters?: { param: string; column: string; inSubquery: string }[]; // subquery filters (e.g. lob)
  dateFilter?: { column: string; label?: string; default?: string }; // enables a From/To date-range filter in the list
  listFilters?: { column: string; label?: string; options: (string | { value: string; label: string })[] }[]; // fixed-option dropdown filters on a plain column
  listColumnLabels?: Record<string, string>;
  rootReadonly?: boolean; // root record is mastered elsewhere: show read-only, never write it
  rootEditHref?: string; // where the "Edit" button links to change the master record
  rootEditableColumns?: string[]; // on a readonly root, the few columns still editable here (e.g. can_buy/can_sell)
  rootHiddenColumns?: string[];
  rootNonEditableColumns?: string[];
  editLockWhen?: { column: string; values: string[] }; // record frozen once column ∈ values (e.g. project stage ACTIVE/INACTIVE)
  onEditStatus?: { column: string; value: string }; // auto-move a status column on every successful edit (e.g. quote → REVISED)
  rootColumnPickers?: Record<string, { db: DbKey; table: string; valueColumn?: string; labelColumn?: string; filter?: string }>;
  status?: StatusConfig;
}
export type AggregateRow = Record<string, unknown> & { __collections?: Record<string, AggregateRow[]> };
export interface AggregateNode { root: Record<string, unknown>; collections: Record<string, AggregateRow[]>; }

// Returned once on the created root of an identity aggregate (see node identity.ts).
// No password is set — the account must reset before it can sign in.
export interface OnboardCredentials { username: string; passwordSet: false; }
export function credentialsOf(node: AggregateNode): OnboardCredentials | undefined {
  return (node.root as { __credentials?: OnboardCredentials }).__credentials;
}

interface Envelope<T> { error: boolean; result: T; msg: string; }
function unwrap<T>(body: Envelope<T>): T {
  if (body.error) throw new Error(body.msg);
  return body.result;
}

export async function getAggregates(): Promise<Aggregate[]> {
  const { data } = await client.get<Envelope<Aggregate[]>>('/aggregate');
  return unwrap(data);
}
export async function getAggregateRows(name: string, params: ListQuery): Promise<ListResult> {
  const { data } = await client.get<Envelope<ListResult>>(`/aggregate/${name}`, { params });
  return unwrap(data);
}
export async function getAggregateNode(name: string, id: string): Promise<AggregateNode> {
  const { data } = await client.get<Envelope<AggregateNode>>(`/aggregate/${name}/${id}`);
  return unwrap(data);
}
export async function createAggregate(name: string, payload: AggregateNode): Promise<AggregateNode> {
  const { data } = await client.post<Envelope<AggregateNode>>(`/aggregate/${name}`, payload);
  return unwrap(data);
}
export async function updateAggregate(name: string, id: string, payload: AggregateNode): Promise<AggregateNode> {
  const { data } = await client.put<Envelope<AggregateNode>>(`/aggregate/${name}/${id}`, payload);
  return unwrap(data);
}

// Pushes a saved Sales Order to SAP (CONTRACT_CREATE) via our own backend, which in
// turn calls the ERP internal SAP outbound gateway — the panel never calls SAP directly.
export async function pushSalesOrderToSap(id: string): Promise<unknown> {
  const { data } = await client.post<Envelope<unknown>>(`/sales-order/${id}/sap-contract`);
  return unwrap(data);
}

// Pushes a saved Purchase Order to SAP (MATERIAL_PO_CREATE) via our own backend, which in
// turn calls the ERP internal SAP outbound gateway — the panel never calls SAP directly.
export async function pushPurchaseOrderToSap(id: string): Promise<unknown> {
  const { data } = await client.post<Envelope<unknown>>(`/purchase-order/${id}/sap-po`);
  return unwrap(data);
}

// Creates a Purchase Order from a Sales Order — resolves vendor → party, creates PO + items,
// updates the parent order's seller_party_id.
export async function createPoFromSalesOrder(salesOrderId: string, dealerId: number): Promise<{ purchaseOrderId: number }> {
  const { data } = await client.post<Envelope<{ purchaseOrderId: number; partyId: number }>>(`/purchase-order/from-sales-order/${salesOrderId}`, { dealer_id: dealerId });
  return unwrap(data);
}
