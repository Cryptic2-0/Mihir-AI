import { useEffect, useState } from 'react';
import type { DbKey, Option } from '@/types';
import { getOptions } from '@/api/console';
import { useMeta } from '@/context/MetaContext';
import { labelColumnFor } from '@/lib/fields';

// Module-level cache: one options fetch per (db, table, label), shared across all
// FkLabel instances so a read-only view doesn't refetch the same reference table.
const cache = new Map<string, Promise<Option[]>>();
function optionsFor(db: DbKey, table: string, label?: string): Promise<Option[]> {
  const key = `${db}.${table}.${label ?? ''}`;
  if (!cache.has(key)) cache.set(key, getOptions(db, table, label).catch(() => []));
  return cache.get(key)!;
}

// Renders the human label for a foreign-key value (e.g. status id 5 -> "Confirmed").
// With `withType`, also shows the option's computed sublabel as a small badge — used for
// order buyer/seller to show whether the party is a Dealer or an IHB.
export default function FkLabel({ db, table, value, withType = false }: { db: DbKey; table: string; value: unknown; withType?: boolean }) {
  const { meta } = useMeta();
  const [label, setLabel] = useState<string>(value == null ? '' : String(value));
  const [sub, setSub] = useState<string>('');

  useEffect(() => {
    if (value === null || value === undefined || value === '') { setLabel(''); setSub(''); return; }
    const refTable = meta?.[db]?.[table];
    const labelCol = refTable ? labelColumnFor(refTable) : undefined;
    optionsFor(db, table, labelCol).then((opts) => {
      const hit = opts.find((o) => String(o.value) === String(value));
      // A matched row whose label column is NULL must fall back to the raw id — otherwise
      // String(null) renders the literal text "null" where the id belongs.
      setLabel(hit?.label != null && hit.label !== '' ? String(hit.label) : String(value));
      setSub(hit?.sublabel != null && hit.sublabel !== '' ? String(hit.sublabel) : '');
    });
  }, [db, table, value, meta]);

  if (withType && sub) {
    return (
      <span className="inline-flex items-center gap-1.5">
        {label}
        <span className="px-1.5 py-0.5 rounded text-[10px] font-bold uppercase tracking-wide bg-indigo-50 text-indigo-600 border border-indigo-200">{sub}</span>
      </span>
    );
  }
  return <>{label}</>;
}
