import type { ColumnMeta, TableMeta } from '@/types';

// Audit columns are backend-managed (timestamps from the DB, created_by/updated_by
// from the logged-in user) — they are never shown as editable form fields.
// deleted_at/deleted_by are stamped by the delete action, not typed by a user.
// Mirrors AUDIT_COLUMNS in node-buildyn-crm/src/crud/audit.ts.
export const AUDIT_COLUMNS = new Set(['created_at', 'updated_at', 'created_by', 'updated_by', 'deleted_at', 'deleted_by']);
export function isAuditColumn(name: string): boolean {
  return AUDIT_COLUMNS.has(name);
}

// System columns are hidden EVERYWHERE (view + edit) — internal plumbing: the
// created_by/updated_by actor ids, the soft-delete columns, and is_deleted. The audit
// TIMESTAMPS created_at / updated_at are intentionally NOT here — they show read-only in
// VIEW mode (see isFormHiddenColumn for the edit-form rule).
export const SYSTEM_COLUMNS = new Set(['created_by', 'updated_by', 'deleted_at', 'deleted_by', 'is_deleted']);
export function isSystemColumn(name: string): boolean {
  return SYSTEM_COLUMNS.has(name);
}

// Hidden from CREATE/EDIT forms: the system columns above PLUS the audit timestamps
// (created_at / updated_at). All of these are backend-managed and never typed by a
// user, so they never appear as editable fields — but the timestamps still render
// read-only in view mode (which filters on isSystemColumn only).
export function isFormHiddenColumn(name: string): boolean {
  return isSystemColumn(name) || isAuditColumn(name);
}

// Login-internal columns for identity aggregates (cas-dealer/cas-employee): the
// server generates username + password_hash and manages the mfa/reset flags on
// create, so they are never shown in the onboarding form. Mirrors
// IDENTITY_MANAGED_COLUMNS in node-buildyn-crm/src/aggregates/types.ts.
export const IDENTITY_MANAGED_COLUMNS = new Set([
  'username',
  'password_hash',
  'must_change_password',
  'mfa_enabled',
  'mfa_secret',
  'password_changed_at',
  'last_login_at',
]);
export function isIdentityManagedColumn(name: string): boolean {
  return IDENTITY_MANAGED_COLUMNS.has(name);
}

const LABEL_OVERRIDES: Record<string, string> = {
  buy_price: 'Sell Price',
  bidder_party_id: 'Bidder Party Code',
  buyer_party_id: 'Buyer User',
};

export function titleCase(snake: string): string {
  if (LABEL_OVERRIDES[snake]) return LABEL_OVERRIDES[snake];
  return snake
    .split('_')
    .map((w) => (w ? w.charAt(0).toUpperCase() + w.slice(1) : w))
    .join(' ');
}

// A quantity or a unit price is never validly zero or negative. Kept deliberately narrow
// (exact quantity/qty + *_price / price) so amount fields that CAN legitimately be zero —
// discounts, taxes, fulfilled/min/max quantities, computed totals — aren't blocked.
export function requiresPositive(name: string): boolean {
  const n = name.toLowerCase();
  return n === 'quantity' || n === 'qty' || n === 'price' || n.endsWith('_price');
}

// Validation error for a single column's value, or null if fine. Quantity/price must be
// > 0; every other numeric field must at least not be negative.
export function numericFieldError(col: ColumnMeta, value: unknown): string | null {
  if (value === null || value === undefined || value === '') return null;
  const num = Number(value);
  if (Number.isNaN(num)) return null;
  if (requiresPositive(col.name)) {
    if (num <= 0) return `${titleCase(col.name)} must be greater than zero`;
  } else if (NUMERIC.has(col.dataType) && num < 0) {
    return `${titleCase(col.name)} cannot be negative`;
  }
  return null;
}

// Special-format columns: a valid email, and an Indian mobile (10 digits starting
// 6–9 — never 0–5). Empty is allowed here; required-ness is enforced separately.
const EMAIL_RE = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;
const MOBILE_COLUMNS = new Set(['mobile', 'mobile_number', 'contact_number', 'alternate_mobile']);
const GST_COLUMNS = new Set(['gst_number', 'gstin', 'gst_no']);
export function isMobileColumn(name: string): boolean {
  return MOBILE_COLUMNS.has(name);
}
export function isGstColumn(name: string): boolean {
  return GST_COLUMNS.has(name);
}
export function fieldFormatError(col: ColumnMeta, value: unknown): string | null {
  if (value === null || value === undefined || value === '') return null;
  const v = String(value).trim();
  if (col.name === 'email') {
    return EMAIL_RE.test(v) ? null : 'Enter a valid email address';
  }
  if (isMobileColumn(col.name)) {
    if (!/^\d{10}$/.test(v)) return 'Mobile number must be 10 digits';
    if (!/^[6-9]/.test(v)) return 'Mobile number must start with 6, 7, 8 or 9';
    return null;
  }
  if (isGstColumn(col.name)) {
    return /^[0-9A-Z]{15}$/.test(v) ? null : 'GST number must be 15 uppercase letters/digits';
  }
  return null;
}

// Sanitise an input value as the user types, per column policy: numbers never carry a
// minus; product code and GST are uppercased; GST is 15 alphanumerics; mobile is 10
// digits. Returns the cleaned value to store.
export function sanitizeFieldInput(col: ColumnMeta, isNumber: boolean, raw: string): string {
  if (isNumber) return raw.replace(/-/g, '');
  if (col.name === 'product_code') return raw.toUpperCase();
  if (isMobileColumn(col.name)) return raw.replace(/\D/g, '').slice(0, 10);
  if (isGstColumn(col.name)) return raw.replace(/[^0-9a-zA-Z]/g, '').toUpperCase().slice(0, 15);
  return raw;
}

export type InputKind =
  | 'readonly' | 'text' | 'textarea' | 'number'
  | 'checkbox' | 'date' | 'datetime' | 'select-enum' | 'select-fk';

const NUMERIC = new Set(['int', 'bigint', 'smallint', 'mediumint', 'tinyint', 'decimal', 'float', 'double']);
const INT_TYPES = new Set(['int', 'bigint', 'smallint', 'mediumint', 'tinyint']);

// The HTML5 <input type="number"> step for a column, matching what MySQL will actually
// store. Integer columns step by 1 (rejects float in the browser); DECIMAL(_,s) steps by
// 10^-s (rejects extra decimals before the SQL truncation would). Falls back to 'any' for
// float/double or when the scale can't be read.
export function numericStep(col: ColumnMeta): string {
  if (INT_TYPES.has(col.dataType)) return '1';
  if (col.dataType === 'decimal') {
    const m = /^decimal\(\s*\d+\s*,\s*(\d+)\s*\)$/i.exec(col.columnType);
    const scale = m ? Number(m[1]) : NaN;
    if (Number.isFinite(scale) && scale >= 0) {
      return scale === 0 ? '1' : `0.${'0'.repeat(scale - 1)}1`;
    }
  }
  return 'any';
}

export function inputKindFor(col: ColumnMeta, mode: 'create' | 'edit'): InputKind {
  if (col.isAutoIncrement) return 'readonly';
  if (col.isPrimaryKey && mode === 'edit') return 'readonly';
  if (col.enumValues && col.enumValues.length) return 'select-enum';
  if (col.fk) return 'select-fk';
  if (col.dataType === 'tinyint' && /tinyint\(1\)/i.test(col.columnType)) return 'checkbox';
  if (NUMERIC.has(col.dataType)) return 'number';
  if (col.dataType === 'date') return 'date';
  if (col.dataType === 'datetime' || col.dataType === 'timestamp') return 'datetime';
  if (['text', 'mediumtext', 'longtext'].includes(col.dataType)) return 'textarea';
  return 'text';
}

export function isRequired(col: ColumnMeta): boolean {
  return !col.nullable && !col.hasDefault && !col.isAutoIncrement;
}

// Pick the most human-readable column to show in a dropdown for this table.
// Prefer a *_name over *_title/*_label over *_code; fall back to the primary key.
export function labelColumnFor(t: TableMeta): string {
  // Explicit overrides for tables whose heuristic-picked column is wrong.
  const LABEL_OVERRIDES: Record<string, string> = {
    supplier_geo_mapping: 'geo_id',
  };
  if (LABEL_OVERRIDES[t.name] && t.columnMap[LABEL_OVERRIDES[t.name]]) {
    return LABEL_OVERRIDES[t.name];
  }
  const notOwnName = /^(username|carrier_name)$/i;
  const patterns = [/name/i, /title/i, /label/i, /(^|_)number$/i, /code/i, /(^|_)key$/i];
  for (const p of patterns) {
    const hit = t.columns.find(
      (c) => !notOwnName.test(c.name) && p.test(c.name) && !c.isPrimaryKey && !isAuditColumn(c.name),
    );
    if (hit) return hit.name;
  }
  return t.primaryKey;
}

// The (db, table) a polymorphic id column currently points at, given the row it lives
// in — e.g. geo_id targets `cas.district` while geo_type is 'DISTRICT'. Cross-DB targets
// are declared as `otherDb:table` (e.g. `cas:district`); a bare `table` resolves inside
// `currentDb`. Undefined until the discriminator is set, which is when the picker has no
// list to show.
export function polymorphicTargetFor(
  col: ColumnMeta,
  row: Record<string, unknown>,
  currentDb: import('@/types').DbKey,
): { db: import('@/types').DbKey; table: string } | undefined {
  if (!col.polymorphicRef) return undefined;
  const discriminator = row[col.polymorphicRef.discriminator];
  if (discriminator === undefined || discriminator === null || discriminator === '') return undefined;
  const target = col.polymorphicRef.targets[String(discriminator)];
  if (!target) return undefined;
  if (target.includes(':')) {
    const [db, table] = target.split(':');
    return { db: db as import('@/types').DbKey, table };
  }
  return { db: currentDb, table: target };
}

// Columns that must be cleared when `changed` changes: a geo_id picked while
// geo_type was 'STATE' is meaningless once the type becomes 'CITY'.
export function dependentsOf(t: TableMeta, changed: string): string[] {
  return t.columns.filter((c) => c.polymorphicRef?.discriminator === changed).map((c) => c.name);
}

export function emptyRecord(t: TableMeta): Record<string, unknown> {
  const rec: Record<string, unknown> = {};
  for (const c of t.columns) {
    if (c.isAutoIncrement) continue;
    if (isSystemColumn(c.name)) continue; // backend-managed
    // Booleans default off, EXCEPT is_active — a new row should be active by default
    // (matches the DB's `is_active DEFAULT 1`), so its toggle starts enabled.
    rec[c.name] =
      c.dataType === 'tinyint' && /tinyint\(1\)/i.test(c.columnType) ? c.name === 'is_active' : '';
  }
  return rec;
}
