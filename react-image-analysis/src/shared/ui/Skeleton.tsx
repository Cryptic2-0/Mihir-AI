// A single shimmering placeholder block. Compose these to skeleton any card.
export function Skeleton({ className = '' }: { className?: string }) {
  return <div className={`skeleton rounded ${className}`} />;
}

// Shimmer stand-in for a stat card (matches the Kpi layout).
export function KpiSkeleton() {
  return (
    <div className="bg-white rounded-xl shadow p-5 h-full">
      <div className="flex items-center gap-3">
        <Skeleton className="w-10 h-10 rounded-lg" />
        <div className="flex-1 space-y-2">
          <Skeleton className="h-3 w-20" />
          <Skeleton className="h-5 w-28" />
        </div>
      </div>
    </div>
  );
}

// Shimmer stand-in for a breakdown-bars / list chart card.
export function BarsSkeleton({ rows = 5 }: { rows?: number }) {
  return (
    <div className="bg-white rounded-xl shadow p-5">
      <Skeleton className="h-4 w-40 mb-4" />
      <div className="space-y-3">
        {Array.from({ length: rows }).map((_, i) => (
          <div key={i} className="space-y-1.5">
            <div className="flex justify-between">
              <Skeleton className="h-3 w-24" />
              <Skeleton className="h-3 w-12" />
            </div>
            <Skeleton className="h-2 w-full rounded-full" />
          </div>
        ))}
      </div>
    </div>
  );
}

// A full dashboard-section skeleton: a KPI row + two chart-grid rows. Shown while a
// page's summary is still loading (heavier ERP queries can take a few seconds).
export function DashboardSkeleton() {
  return (
    <div className="space-y-6">
      <div className="grid grid-cols-2 lg:grid-cols-4 gap-4">
        {Array.from({ length: 4 }).map((_, i) => <KpiSkeleton key={i} />)}
      </div>
      <div className="grid grid-cols-1 lg:grid-cols-3 gap-4">
        {Array.from({ length: 3 }).map((_, i) => (i % 2 ? <PieSkeleton key={i} /> : <BarsSkeleton key={i} />))}
      </div>
      <div className="grid grid-cols-1 lg:grid-cols-3 gap-4">
        {Array.from({ length: 3 }).map((_, i) => (i % 2 ? <BarsSkeleton key={i} /> : <PieSkeleton key={i} />))}
      </div>
    </div>
  );
}

// Shimmer stand-in for a donut/pie card.
export function PieSkeleton() {
  return (
    <div className="bg-white rounded-xl shadow p-5">
      <Skeleton className="h-4 w-40 mb-4" />
      <div className="flex items-center gap-4">
        <Skeleton className="w-32 h-32 rounded-full shrink-0" />
        <div className="flex-1 space-y-2">
          {Array.from({ length: 4 }).map((_, i) => (
            <div key={i} className="flex justify-between">
              <Skeleton className="h-3 w-20" />
              <Skeleton className="h-3 w-10" />
            </div>
          ))}
        </div>
      </div>
    </div>
  );
}
