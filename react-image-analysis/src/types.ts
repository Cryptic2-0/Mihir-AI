// Mirrors DbKey in node-buildyn-crm/src/databases/types.ts.
export type DbKey = 'catalouge' | 'orders' | 'cas' | 'erp' | 'pricing' | 'workflow' | 'shipment';

export interface ColumnMeta {
  name: string;
  dataType: string;
  columnType: string;
  nullable: boolean;
  isPrimaryKey: boolean;
  isAutoIncrement: boolean;
  hasDefault: boolean;
  enumValues?: string[];
  fk?: { table: string; column: string };
  // An id column whose target table is named by a sibling column's value
  // (e.g. employee_geo_mapping.geo_id, chosen by geo_type).
  polymorphicRef?: { discriminator: string; targets: Record<string, string> };
}
export interface TableMeta {
  name: string;
  primaryKey: string;
  columns: ColumnMeta[];
  columnMap: Record<string, ColumnMeta>;
  softDelete: 'is_deleted' | 'deleted_at' | null;
}
export type DbMeta = Record<string, TableMeta>;
export type AllMeta = Record<DbKey, DbMeta>;
export type Row = Record<string, unknown>;
export interface ListResult {
  rows: Row[];
  total: number;
  page: number;
  pageSize: number;
}
export interface ListQuery {
  page?: number;
  pageSize?: number;
  sort?: string;
  dir?: 'ASC' | 'DESC';
  q?: string;
  [filter: string]: unknown;
}
export interface Option {
  value: string | number;
  label: string | number;
  // Optional secondary line (e.g. an employee's emp_code under their name), served
  // by the backend options endpoint for tables configured with a sublabel column.
  sublabel?: string | number;
}
