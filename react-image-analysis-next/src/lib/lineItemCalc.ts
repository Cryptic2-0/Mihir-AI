// Client-side auto-calculation for order line-item rows (sales_order_item, and later
// purchase_order_item — identical money/tax columns). The backend generic CRUD write
// path stores exactly what the panel sends and never recomputes amounts, so the derived
// fields must be computed here and kept read-only so an operator can't make them drift.
//
// Editable drivers: quantity, unit_price, discount_percent.
// Read-only: discount_amount, tax_percent (locked — uses the row's existing value),
//            cgst_amount, sgst_amount, igst_amount, tax_amount, line_total.
// Tax split is intra-state only for now: cgst = sgst = tax/2, igst = 0.
//
// line_total is the PRE-TAX line amount (taxable = qty×price − discount); tax is tracked
// separately in tax_amount / cgst / sgst / igst. This matches the schema, where the order /
// PO header carries both a `line_total` (sum of item line totals) and a `total_amount`
// (line_total + tax) — see recalcHeaderTotals below.

// Tables whose line-item rows auto-calculate. Both carry the identical money/tax columns
// (quantity, unit_price, discount_percent/amount, tax_percent, c/s/igst_amount,
// tax_amount, line_total), so the same formula and read-only treatment apply to each.
export const LINE_ITEM_TABLES = new Set(['sales_order_item', 'purchase_order_item']);

// Fields the operator may edit; everything derived recomputes from these.
export const LINE_ITEM_DRIVER_COLUMNS = new Set(['quantity', 'unit_price', 'discount_percent']);

// Fields rendered read-only. tax_percent is locked (not recomputed) but feeds the formula;
// the rest are computed by recalcLineItem.
export const LINE_ITEM_READONLY_COLUMNS = new Set([
  'discount_amount',
  'tax_percent',
  'cgst_amount',
  'sgst_amount',
  'igst_amount',
  'tax_amount',
  'line_total',
]);

export function isLineItemTable(table: string): boolean {
  return LINE_ITEM_TABLES.has(table);
}
export function isDriverColumn(name: string): boolean {
  return LINE_ITEM_DRIVER_COLUMNS.has(name);
}
export function isReadonlyCalcColumn(name: string): boolean {
  return LINE_ITEM_READONLY_COLUMNS.has(name);
}

// Blank/NaN inputs are treated as 0 so a half-typed field never produces NaN in the row.
function num(v: unknown): number {
  if (v === null || v === undefined || v === '') return 0;
  const n = Number(v);
  return Number.isFinite(n) ? n : 0;
}
// Round to 2 decimals to match the DECIMAL(15,2) money columns.
function round2(n: number): number {
  return Math.round((n + Number.EPSILON) * 100) / 100;
}

// Recompute the derived money/tax fields from a row's drivers + its (locked) tax_percent.
// Returns a patch of ONLY the computed columns, so the caller can spread it over the row
// in a single state update.
export function recalcLineItem(row: Record<string, unknown>): Record<string, unknown> {
  const gross = num(row.quantity) * num(row.unit_price);
  const discountAmount = round2((gross * num(row.discount_percent)) / 100);
  const taxable = gross - discountAmount;
  const taxAmount = round2((taxable * num(row.tax_percent)) / 100);
  const cgst = round2(taxAmount / 2);
  const sgst = round2(taxAmount - cgst); // remainder so cgst + sgst == tax_amount exactly
  const lineTotal = round2(taxable); // pre-tax; header total_amount adds the tax back on
  return {
    discount_amount: discountAmount,
    tax_amount: taxAmount,
    cgst_amount: cgst,
    sgst_amount: sgst,
    igst_amount: 0,
    line_total: lineTotal,
  };
}

// ── Header (order / sales_order / purchase_order) totals ───────────────────────
// The order-family headers don't store hand-typed money; their totals are the roll-up
// of the line items. Keeping them read-only + derived means the header can never drift
// from the items an operator actually edited.

// Root table → the child line-item table whose rows feed its header totals.
const HEADER_ITEM_TABLE: Record<string, string> = {
  sales_order: 'sales_order_item',
  purchase_order: 'purchase_order_item',
};

// Header money columns rendered read-only and recomputed from the items. Only the columns
// that actually exist on a given header table are written/shown (see WorkspaceEdit).
export const HEADER_TOTAL_COLUMNS = new Set([
  'line_total',
  'cgst_amount',
  'sgst_amount',
  'igst_amount',
  'total_amount',
]);

export function headerItemTableFor(rootTable: string): string | undefined {
  return HEADER_ITEM_TABLE[rootTable];
}

// A line item's link to its source line is fixed once the record exists — it identifies
// which order/sales-order line this row fulfils, so it must not be re-pointed via a picker.
// Rendered read-only in the collection editor.
export const FIXED_ASSOCIATION_COLUMNS = new Set(['sales_order_item_id', 'order_item_id']);
export function isFixedAssociationColumn(name: string): boolean {
  return FIXED_ASSOCIATION_COLUMNS.has(name);
}
export function isHeaderTotalColumn(name: string): boolean {
  return HEADER_TOTAL_COLUMNS.has(name);
}

// Sum the line items into header totals. total_amount = pre-tax line_total + all tax,
// so it stays consistent with each item's pre-tax line_total + separate tax columns.
export function recalcHeaderTotals(itemRows: Record<string, unknown>[]): Record<string, number> {
  let lineTotal = 0, cgst = 0, sgst = 0, igst = 0;
  for (const r of itemRows) {
    lineTotal += num(r.line_total);
    cgst += num(r.cgst_amount);
    sgst += num(r.sgst_amount);
    igst += num(r.igst_amount);
  }
  lineTotal = round2(lineTotal);
  cgst = round2(cgst);
  sgst = round2(sgst);
  igst = round2(igst);
  return {
    line_total: lineTotal,
    cgst_amount: cgst,
    sgst_amount: sgst,
    igst_amount: igst,
    total_amount: round2(lineTotal + cgst + sgst + igst),
  };
}
