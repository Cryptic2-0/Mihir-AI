/**
 * Shimmering placeholders, in the CRM panel's way of loading.
 *
 * The panel draws the SHAPE of what is coming (`shared/ui/Skeleton.tsx` there:
 * `Skeleton`, `KpiSkeleton`, `DashboardSkeleton`) rather than a card saying
 * "Loading…". These are the same idea for this module's screens, built on the
 * same `.skeleton` shimmer class in `src/index.css`. Pair them with
 * `useDelayed` so a fast load shows nothing at all.
 */

/** One shimmering block. Compose these to sketch any card. */
export function Skeleton({ className = "" }) {
  return <div className={`skeleton rounded ${className}`} aria-hidden="true" />;
}

/** A row of counter tiles, the strip most screens open with. */
export function CountersSkeleton({ tiles = 4 }) {
  return (
    <div className="grid grid-cols-2 lg:grid-cols-4 gap-3">
      {Array.from({ length: tiles }).map((_, i) => (
        <div key={i} className="bg-card border border-divider rounded-2xl p-4 space-y-2">
          <Skeleton className="h-3 w-20" />
          <Skeleton className="h-5 w-14" />
        </div>
      ))}
    </div>
  );
}

/** A list or table: a header line and `rows` rows of a few cells each. */
export function ListSkeleton({ rows = 8, columns = 5 }) {
  return (
    <div className="bg-card border border-divider rounded-2xl p-4 space-y-4">
      <Skeleton className="h-4 w-48" />
      <div className="divide-y divide-divider">
        {Array.from({ length: rows }).map((_, row) => (
          <div key={row} className="flex items-center gap-4 py-3">
            <Skeleton className="h-10 w-10 shrink-0 rounded-lg" />
            {Array.from({ length: columns - 1 }).map((__, cell) => (
              <Skeleton
                key={cell}
                className={`h-3 ${cell === 0 ? "w-40" : cell % 2 ? "w-20" : "w-28"}`}
              />
            ))}
          </div>
        ))}
      </div>
    </div>
  );
}

/** What a list screen looks like before its first rows: counters, then the list. */
export function ScreenSkeleton({ tiles = 4, rows = 8, columns = 5, label = "Loading" }) {
  return (
    <div className="flex flex-col gap-6" role="status" aria-label={label}>
      {tiles > 0 && <CountersSkeleton tiles={tiles} />}
      <ListSkeleton rows={rows} columns={columns} />
    </div>
  );
}
