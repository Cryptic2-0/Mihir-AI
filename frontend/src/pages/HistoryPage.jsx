/**
 * Match history: every check that has run.
 *
 * A match writes nothing to the index — it is a read — so `matches.csv` is the
 * only record that the check happened at all. That is why this screen exists
 * and why it is not derivable from the corpus.
 *
 * The log holds one row *per candidate*; this screen shows one row *per
 * check*. The fold happens here rather than on the server because the log's
 * grain is the thing an auditor joins on, and flattening it in the API would
 * make the interesting version of the data the one you cannot get.
 */
import { useCallback, useEffect, useMemo, useState } from "react";

import DataTable, { nextSort } from "../components/DataTable.jsx";
import {
  DownloadButton,
  Endpoint,
  Notice,
  PageHeading,
  SearchInput,
  Section,
  Stat,
  StatRow,
} from "../components/Bits.jsx";
import { getMatches, matchesCsvUrl } from "../api.js";
import { HISTORY_COLUMNS } from "../lib/fields.js";
import { count, usd } from "../lib/format.js";

/** One row per `match_id`, built from that check's rank-0 candidate. */
function foldChecks(records) {
  const checks = new Map();
  for (const row of records) {
    const key = row.match_id || row.match_row_id;
    const existing = checks.get(key);
    // Rank 0 is the closest candidate, and its image_score is the number the
    // check was decided on. Rows arrive in file order, not rank order, so the
    // best is chosen rather than assumed.
    if (!existing || row.candidate_rank < existing.candidate_rank) {
      checks.set(key, row);
    }
  }
  return Array.from(checks.values()).map((row) => ({
    checked_at: row.checked_at,
    match_id: row.match_id,
    query_image_id: row.query_image_id,
    query_url: row.query_url,
    // The closest candidate, carried through rather than dropped: "what did we
    // compare it against" is half the question this log exists to answer, and
    // the id alone cannot be opened — the URL is where the bytes still are.
    candidate_image_id: row.candidate_image_id,
    candidate_url: row.candidate_url,
    total_candidates: row.total_candidates,
    best_score: row.image_score,
    verdict: row.verdict,
    ranked_by: row.ranked_by,
    total_tokens: row.total_tokens,
    cost_usd: row.cost_usd,
  }));
}

export default function HistoryPage({ baseUrl, live, revision, onOpenMatch }) {
  const [records, setRecords] = useState([]);
  const [totals, setTotals] = useState(null);
  const [error, setError] = useState("");
  const [filter, setFilter] = useState("");
  const [sort, setSort] = useState({ key: "checked_at", dir: "desc" });

  const load = useCallback(() => {
    if (!live) {
      setRecords([]);
      return;
    }
    getMatches(baseUrl, { limit: 1000 })
      .then((body) => {
        setRecords(body.records || []);
        setTotals(body.totals || null);
        setError("");
      })
      .catch((exc) => {
        setRecords([]);
        setError(exc.message);
      });
  }, [baseUrl, live]);

  useEffect(load, [load, revision]);

  const checks = useMemo(() => foldChecks(records), [records]);

  const visible = useMemo(() => {
    if (!filter.trim()) return checks;
    const needle = filter.trim().toLowerCase();
    return checks.filter((row) => JSON.stringify(row).toLowerCase().includes(needle));
  }, [checks, filter]);

  // The server's totals, not this screen's: usage is stamped on every row of a
  // check, so the log already de-duplicates it per `match_id` — and it counts
  // the whole file rather than the 1,000 rows fetched here.
  const tokens = totals?.total_tokens ?? checks.reduce((sum, row) => sum + (row.total_tokens || 0), 0);
  const spend = totals?.total_cost_usd ?? checks.reduce((sum, row) => sum + (row.cost_usd || 0), 0);

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: "16px" }}>
      <PageHeading title="Match history">
        Every check that has run. A match writes nothing to the index, so this log is the only
        record it happened.
      </PageHeading>

      <StatRow>
        <Stat label="Checks" value={count(totals?.checks ?? checks.length)} />
        <Stat label="Showing" value={count(visible.length)} />
        <Stat label="Candidate rows" value={count(totals?.rows ?? records.length)} />
        <Stat label="Tokens" value={count(tokens)} />
        <Stat label="Spend" value={usd(spend)} />
      </StatRow>

      {error && <Notice>{error}</Notice>}

      <Section
        bodyless
        title={<Endpoint>GET /api/v1/main/matches</Endpoint>}
        aside={
          <div style={{ display: "flex", alignItems: "center", gap: "6px", flexWrap: "wrap" }}>
            <SearchInput
              value={filter}
              onChange={setFilter}
              placeholder="Filter by id or URL…"
              width="210px"
            />
            <DownloadButton href={matchesCsvUrl(baseUrl)}>Download match log</DownloadButton>
          </div>
        }
      >
        <DataTable
          columns={HISTORY_COLUMNS}
          rows={visible}
          sort={sort}
          onSort={(key) => setSort((current) => nextSort(current, key))}
          onSelectRow={(row) => row.query_url && onOpenMatch(row.query_url)}
          rowKey={(row, index) => row.match_id || index}
          maxHeight="70vh"
          emptyMessage={live ? "No checks have run yet." : "No API is answering at this address."}
        />
        <div
          style={{
            padding: "10px 16px",
            borderTop: "1px solid var(--vv-border)",
            fontSize: "11px",
            color: "var(--vv-faint)",
          }}
        >
          Click a row to reopen that check on the Match screen.
        </div>
      </Section>
    </div>
  );
}
