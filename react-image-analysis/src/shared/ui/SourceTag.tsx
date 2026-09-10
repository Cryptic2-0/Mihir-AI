// A small debug badge that says which backend serves a page's data. Two backends
// feed this console:
//   • console-api  → the node-buildyn-crm service (/console-api/*), reading a MySQL
//                    schema (catalouge / orders / cas). The db is shown after a dot.
//   • cas-api      → SSML CAS directly (auth, access requests).
// It exists purely to make "where did this data come from?" obvious while debugging.
interface Props {
  api: 'console-api' | 'cas-api';
  db?: string; // the MySQL schema, when served via console-api
  className?: string;
}

export default function SourceTag({ api, db, className }: Props) {
  const title =
    api === 'console-api'
      ? `Data source: node-buildyn-crm (/console-api)${db ? ` → ${db} schema` : ''}`
      : 'Data source: CAS (cas.api…/v1)';
  return (
    <span
      title={title}
      className={`inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[11px] font-semibold bg-amber-50 text-amber-700 border border-amber-200 align-middle ${className ?? ''}`}
    >
      <span aria-hidden className="opacity-60">◈</span>
      {api}
      {db && <span className="opacity-70">·{db}</span>}
    </span>
  );
}
