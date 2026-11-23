import { useSearchParams } from "react-router-dom";
import { useSearchWriter } from "./searchWriter.js";

const PARAMS = { dealerId: "dealer_id", postUser: "post_user", states: "state", pipelineState: "pipeline_state", stages: "stage" };

// Keep inbound report links, the visible controls and browser history in sync.
// `words` names the list filters whose values are words (stage names) rather
// than numbers (state ids), so they are read back as text.
export function useReportFilters(defaults, { words = [] } = {}) {
  const [params] = useSearchParams();
  // Through the shared writer, so an update builds on the query as it stands
  // now -- including another hook's write earlier in the same click.
  const write = useSearchWriter();
  const resolveDefaults = (query) => typeof defaults === "function" ? defaults(query) : defaults;
  const read = (query) => Object.fromEntries(Object.entries(resolveDefaults(query)).map(([key, fallback]) => {
    const name = PARAMS[key] || key;
    let value = query.get(name) ?? fallback;
    if (Array.isArray(fallback)) {
      value = words.includes(key)
        ? query.getAll(name).filter(Boolean)
        : query.getAll(name).map(Number).filter(Number.isSafeInteger);
    }
    else if (typeof fallback === "number") {
      value = Number(value);
      if (!Number.isSafeInteger(value) || value < 0) value = fallback;
    }
    return [key, value];
  }));
  return [read(params), (update) => write((current) => {
    const next = typeof update === "function" ? update(read(current)) : update;
    const query = new URLSearchParams(current);
    for (const [key, fallback] of Object.entries(resolveDefaults(current))) {
      const name = PARAMS[key] || key;
      const value = next[key] ?? fallback;
      query.delete(name);
      if (Array.isArray(value)) value.forEach((item) => query.append(name, String(item)));
      else query.set(name, String(value));
    }
    // Defaults can depend on the next pipeline status, rather than the old URL.
    for (const [key, fallback] of Object.entries(resolveDefaults(query))) {
      if (next[key] === fallback) query.delete(PARAMS[key] || key);
    }
    return query;
  })];
}
