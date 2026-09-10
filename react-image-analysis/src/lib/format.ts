// Indian rupee formatting with lakh/crore grouping (e.g. ₹12,29,686).
export function formatINR(n: number): string {
  return '₹' + Number(n || 0).toLocaleString('en-IN', { maximumFractionDigits: 0 });
}

// Compact rupees for axes/badges (₹1.2L, ₹3.4Cr).
export function compactINR(n: number): string {
  const v = Number(n || 0);
  if (v >= 1e7) return `₹${(v / 1e7).toFixed(1)}Cr`;
  if (v >= 1e5) return `₹${(v / 1e5).toFixed(1)}L`;
  if (v >= 1e3) return `₹${(v / 1e3).toFixed(0)}K`;
  return `₹${v}`;
}

export function shortDate(iso: string): string {
  // Backend returns "YYYY-MM-DD HH:MM:SS"; show "DD Mon, HH:MM".
  const [d, t] = iso.split(' ');
  if (!d) return iso;
  const [, m, day] = d.split('-');
  const months = ['', 'Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
  return `${day} ${months[Number(m)] ?? m}${t ? ', ' + t.slice(0, 5) : ''}`;
}

export function parseWorkflowDate(dt: any): string {
  if (!dt) return 'N/A';
  if (Array.isArray(dt)) {
    const [year, month, day, hour = 0, minute = 0, second = 0] = dt;
    try {
      const d = new Date(year, (month || 1) - 1, day || 1, hour || 0, minute || 0, second || 0);
      return d.toLocaleString('en-IN', {
        day: '2-digit',
        month: 'short',
        year: 'numeric',
        hour: '2-digit',
        minute: '2-digit',
        hour12: true,
      });
    } catch (e) {
      return `${year}-${month}-${day} ${hour}:${minute}`;
    }
  }
  try {
    const d = new Date(dt);
    if (!isNaN(d.getTime())) {
      return d.toLocaleString('en-IN', {
        day: '2-digit',
        month: 'short',
        year: 'numeric',
        hour: '2-digit',
        minute: '2-digit',
        hour12: true,
      });
    }
  } catch (e) {}
  return String(dt);
}
