import type { ColumnMeta, DbKey, Row, TableMeta } from '@/types';
import { titleCase } from '@/lib/fields';
import Pagination from '@/shared/ui/Pagination';
import FkLabel from '@/shared/ui/FkLabel';
import PartyUserLink from '@/shared/ui/PartyUserLink';
import Toggle from '@/shared/ui/Toggle';

const isTruthy = (v: unknown) => v === 1 || v === '1' || v === true || v === 'true';

interface Props {
  table: TableMeta;
  rows: Row[];
  page: number;
  pageSize: number;
  total: number;
  sort?: string;
  dir: 'ASC' | 'DESC';
  onSort: (col: string) => void;
  onPage: (p: number) => void;
  onEdit: (id: string) => void;
  onDelete: (row: Row) => void;
  onView?: (row: Row) => void;
  extraAction?: { label: string; onClick: (row: Row) => void };
  editLabel?: string;
  hideEdit?: boolean;
  hideDelete?: boolean;
  db?: DbKey; // when set, FK columns render their human label instead of the raw id
  columnLabels?: Record<string, string>; // per-column header overrides, e.g. { code: 'Pincode' }
  boolToggleCols?: string[]; // columns rendered as an interactive switch (e.g. can_buy/can_sell)
  onToggleBool?: (row: Row, colName: string, next: boolean) => void; // persist a switch flip
  linkColumns?: Record<string, (row: Row) => string>; // column → href builder for clickable cells
}

function renderCellContent(colName: string, val: unknown, db?: DbKey): React.ReactNode {
  if (val === null || val === undefined || val === '') {
    return <span className="text-slate-300 font-mono select-none">—</span>;
  }

  // Timestamps show a friendly 12-hour time without seconds (e.g. 2026-08-10 2:48 PM).
  // Parsed straight off the "YYYY-MM-DD HH:mm:ss" string so there is no timezone shift.
  if (typeof val === 'string') {
    const m = /^(\d{4}-\d{2}-\d{2})[ T](\d{2}):(\d{2}):\d{2}/.exec(val);
    if (m) {
      let h = parseInt(m[2], 10);
      const ampm = h >= 12 ? 'PM' : 'AM';
      h = h % 12 || 12;
      return <span className="tabular-nums text-slate-600">{`${m[1]} ${h}:${m[3]} ${ampm}`}</span>;
    }
  }

  // Primary flag reads as Primary / Secondary, not a 1 / 0 or an Active/Inactive badge.
  if (colName === 'is_primary') {
    const primary = val === 1 || val === '1' || val === true || val === 'true';
    return primary ? (
      <span className="inline-flex items-center gap-1.5 px-2.5 py-0.5 rounded-full text-[11px] font-bold bg-amber-50 text-amber-700 border border-amber-200/80">
        Primary
      </span>
    ) : (
      <span className="inline-flex items-center gap-1.5 px-2.5 py-0.5 rounded-full text-[11px] font-semibold bg-slate-100 text-slate-500 border border-slate-200">
        Secondary
      </span>
    );
  }

  // 1. Active / Status Badge formatting
  const isStatusCol =
    colName === 'is_active' ||
    colName === 'active' ||
    colName === 'status' ||
    colName === 'is_deleted';

  if (isStatusCol || typeof val === 'boolean') {
    const isValTrue =
      val === 1 ||
      val === '1' ||
      val === true ||
      val === 'true' ||
      val === 'ACTIVE' ||
      val === 'APPROVED' ||
      val === 'LIVE';

    const isValFalse =
      val === 0 ||
      val === '0' ||
      val === false ||
      val === 'false' ||
      val === 'INACTIVE' ||
      val === 'DISABLED';

    if (isValTrue) {
      return (
        <span className="inline-flex items-center gap-1.5 px-2.5 py-0.5 rounded-full text-[11px] font-bold bg-emerald-50 text-emerald-700 border border-emerald-200/80 shadow-2xs">
          <span className="w-1.5 h-1.5 rounded-full bg-emerald-500 animate-pulse"></span>
          Active
        </span>
      );
    }
    if (isValFalse) {
      return (
        <span className="inline-flex items-center gap-1.5 px-2.5 py-0.5 rounded-full text-[11px] font-bold bg-rose-50 text-rose-700 border border-rose-200/80">
          <span className="w-1.5 h-1.5 rounded-full bg-rose-400"></span>
          Inactive
        </span>
      );
    }
  }

  // 2. Percentage & Rate Formatting (e.g., Margin %, Negotiation %)
  const isPercentCol =
    colName.toLowerCase().includes('margin') ||
    colName.toLowerCase().includes('pct') ||
    colName.toLowerCase().includes('percent') ||
    colName.toLowerCase().includes('negotiation');

  if (isPercentCol && !isNaN(Number(val))) {
    const num = Number(val);
    const formatted = num.toFixed(2) + '%';
    return (
      <span className="font-mono font-bold text-slate-800 bg-slate-100/80 px-2 py-0.5 rounded border border-slate-200/60">
        {formatted}
      </span>
    );
  }

  // 3. ID / Code formatting
  if (colName === 'id' || colName.endsWith('_code') || colName.endsWith('_id')) {
    return <span className="font-mono font-semibold text-slate-700">{String(val)}</span>;
  }

  if (typeof val === 'object') {
    return <span className="font-mono text-xs text-slate-500">{JSON.stringify(val)}</span>;
  }

  return String(val);
}

export default function DataTable(props: Props) {
  const { table, rows, sort, dir, onSort, onEdit, onDelete, extraAction, editLabel = 'Edit', hideDelete } = props;

  // Only free-text columns (name / title / description …) get capped + truncated — IDs,
  // codes and numbers are identifiers and must show in full, so they keep their natural
  // width. Detected by name or a text data type.
  const isLongTextCol = (c: ColumnMeta) =>
    /(^|_)(name|title|description|desc|label|remark|remarks|note|notes|address|comment|comments)(_|$)/i.test(c.name) ||
    ['text', 'mediumtext', 'longtext', 'tinytext'].includes((c.dataType || '').toLowerCase());

  return (
    <div className="bg-white rounded-2xl shadow-xs border border-slate-200/80 overflow-hidden">
      <div className="overflow-x-auto">
        <table className="w-full text-left border-collapse text-xs">
          <thead>
            <tr className="bg-slate-50/90 border-b border-slate-200 text-[11px] font-bold text-slate-500 uppercase tracking-wider">
              {table.columns.map((c) => (
                <th
                  key={c.name}
                  onClick={() => onSort(c.name)}
                  className="py-3 px-4 font-bold text-slate-600 cursor-pointer select-none whitespace-nowrap hover:text-slate-900 hover:bg-slate-100/60 transition"
                >
                  {props.columnLabels?.[c.name] ?? titleCase(c.name)}
                  {sort === c.name ? (dir === 'ASC' ? ' ▲' : ' ▼') : ''}
                </th>
              ))}
              <th className="py-3 px-4 text-right font-bold text-slate-600">Actions</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-slate-100 font-medium">
            {rows.map((row, i) => (
              <tr key={i} className="hover:bg-slate-50/80 transition-colors">
                {table.columns.map((c) => {
                  const isToggle = props.boolToggleCols?.includes(c.name) && props.onToggleBool;
                  const isFk = c.fk && props.db && row[c.name] !== null && row[c.name] !== undefined && row[c.name] !== '';
                  const isPartyUser = c.fk?.table === 'party' && props.db;
                  const linkBuilder = props.linkColumns?.[c.name];
                  const content = isToggle ? (
                    <Toggle
                      variant="switch"
                      size="sm"
                      checked={isTruthy(row[c.name])}
                      onChange={(next) => props.onToggleBool?.(row, c.name, next)}
                    />
                  ) : linkBuilder && row[c.name] ? (
                    <a href={linkBuilder(row)} className="text-blue-700 hover:text-blue-900 font-semibold hover:underline">{String(row[c.name])}</a>
                  ) : isPartyUser ? (
                    <PartyUserLink db={props.db!} partyId={row[c.name]} />
                  ) : isFk ? (
                    <FkLabel db={props.db!} table={c.fk!.table} value={row[c.name]} />
                  ) : (
                    renderCellContent(c.name, row[c.name], props.db)
                  );
                  return (
                    <td key={c.name} className="py-3 px-4 text-slate-700 whitespace-nowrap align-middle">
                      {/* Only long free-text (name/title/…) is capped + truncated with … and a hover
                          tooltip; IDs, codes and numbers show in full at their natural width. */}
                      {!isToggle && isLongTextCol(c) ? (
                        <div className="truncate max-w-[260px]" title={String(row[c.name] ?? '')}>{content}</div>
                      ) : content}
                    </td>
                  );
                })}
                <td className="py-3 px-4 text-right whitespace-nowrap">
                  <div className="flex items-center justify-end gap-1.5">
                    {props.onView && (
                      <button
                        onClick={() => props.onView?.(row)}
                        className="text-xs font-bold px-2.5 py-1 rounded-lg text-blue-700 bg-blue-50 hover:bg-blue-600 hover:text-white transition shadow-2xs cursor-pointer"
                      >
                        View
                      </button>
                    )}
                    {extraAction && (
                      <button
                        onClick={() => extraAction.onClick(row)}
                        className="text-xs font-semibold px-2.5 py-1 rounded-lg text-slate-600 bg-slate-100 hover:bg-slate-200 transition"
                      >
                        {extraAction.label}
                      </button>
                    )}
                    {!props.hideEdit && onEdit && (
                      <button
                        onClick={() => onEdit(String(row[table.primaryKey]))}
                        className="text-xs font-bold px-2.5 py-1 rounded-lg text-indigo-600 bg-indigo-50 hover:bg-indigo-600 hover:text-white transition shadow-2xs cursor-pointer"
                      >
                        {editLabel}
                      </button>
                    )}
                    {!hideDelete && (
                      <button
                        onClick={() => onDelete(row)}
                        className="text-xs font-bold px-2.5 py-1 rounded-lg text-rose-600 bg-rose-50 hover:bg-rose-600 hover:text-white transition shadow-2xs cursor-pointer"
                      >
                        Delete
                      </button>
                    )}
                  </div>
                </td>
              </tr>
            ))}
            {rows.length === 0 && (
              <tr>
                <td colSpan={table.columns.length + 1} className="py-12 text-center text-slate-400 font-medium">
                  No records found
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </div>
      <div className="p-4 border-t border-slate-100 bg-slate-50/40">
        <Pagination page={props.page} pageSize={props.pageSize} total={props.total} onPage={props.onPage} />
      </div>
    </div>
  );
}
