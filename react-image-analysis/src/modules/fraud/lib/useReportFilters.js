import { useSearchParams } from "react-router-dom";

const PARAMS = { dealerId: "dealer_id", states: "state", pipelineState: "pipeline_state" };

// Keep inbound report links, the visible controls and browser history in sync.
export function useReportFilters(defaults) {
  const [params, setParams] = useSearchParams();
  const read = (query) => Object.fromEntries(Object.entries(defaults).map(([key, fallback]) => {
    const name = PARAMS[key] || key;
    let value = query.get(name) ?? fallback;
    if (Array.isArray(fallback)) value = query.getAll(name).map(Number).filter(Number.isSafeInteger);
    else if (typeof fallback === "number") {
      value = Number(value);
      if (!Number.isSafeInteger(value) || value < 0) value = fallback;
    }
    return [key, value];
  }));
  return [read(params), (update) => setParams((current) => {
    const next = typeof update === "function" ? update(read(current)) : update;
    const query = new URLSearchParams(current);
    for (const [key, fallback] of Object.entries(defaults)) {
      const name = PARAMS[key] || key;
      const value = next[key] ?? fallback;
      query.delete(name);
      if (Array.isArray(value)) value.forEach((item) => query.append(name, String(item)));
      else if (value !== fallback) query.set(name, String(value));
    }
    return query;
  })];
}
