import { describe, it, expect } from 'vitest';
import { labelColumnFor } from './fields';
import type { ColumnMeta, TableMeta } from '@/types';

const c = (name: string, extra: Partial<ColumnMeta> = {}): ColumnMeta => ({
  name, dataType: 'varchar', columnType: 'varchar(64)', nullable: true,
  isPrimaryKey: false, isAutoIncrement: false, hasDefault: false, ...extra,
});
const t = (name: string, cols: ColumnMeta[]): TableMeta => ({
  name, primaryKey: 'id', softDelete: null,
  columns: [c('id', { isPrimaryKey: true, isAutoIncrement: true }), ...cols],
  columnMap: Object.fromEntries(cols.map((x) => [x.name, x])),
});

describe('labelColumnFor', () => {
  it('labels a shipment by its number, not by the carrier', () => {
    // carrier_name is the courier's name and is nullable — picking it labelled every
    // shipment FK with a blank, which surfaced as the literal text "null".
    const shipment = t('shipment', [
      c('purchase_order_id'), c('shipment_number', { nullable: false }),
      c('carrier_name'), c('tracking_number'), c('shipment_status_code', { nullable: false }),
    ]);
    expect(labelColumnFor(shipment)).toBe('shipment_number');
  });

  it('still prefers a real name column over a code', () => {
    const dealer = t('dealer', [c('dealer_code', { nullable: false }), c('dealer_name'), c('firm_name')]);
    expect(labelColumnFor(dealer)).toBe('dealer_name');
  });

  it('keeps a bare name column for party', () => {
    const party = t('party', [c('name', { nullable: false }), c('party_type_code', { nullable: false }), c('mobile')]);
    expect(labelColumnFor(party)).toBe('name');
  });

  it('keeps a nullable business number when it is the only identifier', () => {
    // sales_order.so_number is NULL until the SO is confirmed, but it is still the label.
    const salesOrder = t('sales_order', [
      c('so_number'), c('order_id', { nullable: false }), c('category_key', { nullable: false }),
    ]);
    expect(labelColumnFor(salesOrder)).toBe('so_number');
  });

  it('ignores username so a login FK is not labelled by its handle', () => {
    const employee = t('employee', [c('username', { nullable: false }), c('emp_name')]);
    expect(labelColumnFor(employee)).toBe('emp_name');
  });

  it('falls back to the primary key when nothing is human-readable', () => {
    expect(labelColumnFor(t('shipment_item', [c('shipment_id'), c('quantity')]))).toBe('id');
  });
});
