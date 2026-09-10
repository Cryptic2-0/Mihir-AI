import { useEffect, useState } from 'react';
import type { Option } from '@/types';
import { getOptions } from '@/api/console';

// The lines of business, from catalogue `line_of_business` (value = line_code, e.g. TMT).
// Fetched rather than hardcoded so adding a LOB needs no code change — the same source
// the orders workspace uses for its LOB chip bar.
export function useLobs(): Option[] {
  const [lobs, setLobs] = useState<Option[]>([]);
  useEffect(() => {
    let alive = true;
    getOptions('catalouge', 'line_of_business', 'line_name')
      .then((o) => { if (alive) setLobs(o); })
      .catch(() => {});
    return () => { alive = false; };
  }, []);
  return lobs;
}
