/**
 * The shell: header, four screens, footer.
 *
 * The API base lives here rather than in a module constant because it is
 * editable in the header — a reviewer pointing this at a staging box should
 * not have to rebuild anything. Every page takes it as a prop, and the pill
 * next to the box says whether anything answered.
 */
import { useCallback, useEffect, useRef, useState } from "react";

import CorpusPage from "./pages/CorpusPage.jsx";
import HistoryPage from "./pages/HistoryPage.jsx";
import IngestPage from "./pages/IngestPage.jsx";
import MatchPage from "./pages/MatchPage.jsx";
import { DEFAULT_BASE, getStats } from "./api.js";
import { DEFAULT_THEME, MONO, THEMES, themeById, themeVars } from "./theme.js";

const SCREENS = [
  { id: "ingest", label: "Ingest" },
  { id: "match", label: "Match" },
  { id: "history", label: "History" },
  { id: "corpus", label: "Corpus" },
];

const STORAGE_KEY = "vv.prefs";

function loadPrefs() {
  try {
    return JSON.parse(window.localStorage.getItem(STORAGE_KEY) || "{}");
  } catch {
    return {};
  }
}

export default function App() {
  const saved = useRef(loadPrefs()).current;
  const [theme, setTheme] = useState(saved.theme || DEFAULT_THEME);
  const [screen, setScreen] = useState("match");
  const [baseUrl, setBaseUrl] = useState(saved.baseUrl || DEFAULT_BASE);
  const [connection, setConnection] = useState("checking");

  // A match run on one screen has to show up in the history on another, and a
  // fresh ingest has to move the corpus counters. Bumping this is how a screen
  // says "the server state changed" without any of them importing each other.
  const [revision, setRevision] = useState(0);
  const changed = useCallback(() => setRevision((n) => n + 1), []);

  // Carried between screens: clicking a row in the history reopens that check
  // on the Match screen, which means handing it a URL to start from.
  const [handoff, setHandoff] = useState(null);

  useEffect(() => {
    window.localStorage.setItem(STORAGE_KEY, JSON.stringify({ theme, baseUrl }));
  }, [theme, baseUrl]);

  useEffect(() => {
    // Debounced, because this fires on every keystroke in the base-URL box and
    // each one would otherwise be a request to a host that is still half-typed.
    const controller = new AbortController();
    const timer = window.setTimeout(() => {
      setConnection("checking");
      getStats(baseUrl, controller.signal)
        .then(() => setConnection("live"))
        .catch(() => setConnection("offline"));
    }, 350);
    return () => {
      window.clearTimeout(timer);
      controller.abort();
    };
  }, [baseUrl, revision]);

  const live = connection === "live";
  const connectionLabel =
    connection === "checking" ? "checking…" : live ? "live" : "no API";

  const openMatch = useCallback((url) => {
    setHandoff({ url, at: Date.now() });
    setScreen("match");
  }, []);

  const shared = { baseUrl, live, onChanged: changed, revision };

  return (
    <div style={themeVars(theme)}>
      <div
        style={{
          minHeight: "100vh",
          display: "flex",
          flexDirection: "column",
          background: "var(--vv-bg)",
          color: "var(--vv-text)",
          fontSize: "13px",
        }}
      >
        <header
          style={{
            display: "flex",
            alignItems: "center",
            gap: "12px 16px",
            flexWrap: "wrap",
            minHeight: "52px",
            padding: "8px 20px",
            borderBottom: "1px solid var(--vv-border)",
            background: "var(--vv-surface)",
            position: "sticky",
            top: 0,
            zIndex: 20,
          }}
        >
          <div
            style={{
              display: "flex",
              alignItems: "center",
              gap: "8px",
              fontWeight: 600,
              letterSpacing: "-.01em",
              whiteSpace: "nowrap",
              flex: "none",
            }}
          >
            <span
              style={{
                width: "22px",
                height: "22px",
                borderRadius: "4px",
                background: "var(--vv-accent)",
                color: "var(--vv-accent-fg)",
                display: "grid",
                placeItems: "center",
                fontSize: "11px",
                fontWeight: 600,
              }}
            >
              VV
            </span>
            Visit Verification
          </div>

          <nav
            className="vv-scroll"
            style={{ display: "flex", gap: "2px", marginLeft: "8px", minWidth: 0, overflowX: "auto" }}
          >
            {SCREENS.map((entry) => {
              const on = entry.id === screen;
              return (
                <button
                  key={entry.id}
                  type="button"
                  onClick={() => setScreen(entry.id)}
                  style={{
                    height: "32px",
                    padding: "0 12px",
                    display: "inline-flex",
                    alignItems: "center",
                    borderRadius: "999px",
                    border: `1px solid ${on ? "var(--vv-accent-border)" : "transparent"}`,
                    background: on ? "var(--vv-accent-subtle)" : "transparent",
                    color: on ? "var(--vv-accent)" : "var(--vv-muted)",
                    fontSize: "13px",
                    fontWeight: 500,
                    cursor: "pointer",
                    whiteSpace: "nowrap",
                  }}
                >
                  {entry.label}
                </button>
              );
            })}
          </nav>

          <span style={{ flex: 1 }} />

          <div style={{ display: "flex", alignItems: "center", gap: "6px", minWidth: 0, flex: "0 1 auto" }}>
            <span
              style={{
                fontSize: "11px",
                color: "var(--vv-faint)",
                textTransform: "uppercase",
                letterSpacing: ".06em",
                flex: "none",
              }}
            >
              API
            </span>
            <input
              value={baseUrl}
              onChange={(event) => setBaseUrl(event.target.value)}
              spellCheck="false"
              placeholder="http://localhost:8000"
              style={{
                height: "26px",
                flex: "0 1 190px",
                minWidth: "110px",
                padding: "0 8px",
                borderRadius: "6px",
                border: "1px solid var(--vv-border-strong)",
                background: "var(--vv-surface)",
                color: "var(--vv-text)",
                fontFamily: MONO,
                fontSize: "11px",
              }}
            />
            <span
              title={live ? "The API answered /api/v1/stats" : "Nothing answered at this address"}
              style={{
                display: "inline-flex",
                alignItems: "center",
                gap: "5px",
                height: "22px",
                padding: "0 9px",
                borderRadius: "999px",
                fontSize: "11px",
                fontWeight: 500,
                whiteSpace: "nowrap",
                background: live ? "var(--vv-ok-bg)" : "var(--vv-sunken)",
                border: `1px solid ${live ? "var(--vv-ok-border)" : "var(--vv-border)"}`,
                color: live ? "var(--vv-ok)" : "var(--vv-faint)",
              }}
            >
              {connectionLabel}
            </span>
          </div>

          <div
            style={{
              display: "flex",
              alignItems: "center",
              gap: "4px",
              paddingLeft: "12px",
              borderLeft: "1px solid var(--vv-border)",
              flex: "none",
            }}
          >
            {THEMES.map((entry) => {
              const on = entry.id === theme;
              return (
                <button
                  key={entry.id}
                  type="button"
                  title={entry.title}
                  aria-label={entry.title}
                  onClick={() => setTheme(entry.id)}
                  style={{
                    width: "26px",
                    height: "26px",
                    display: "grid",
                    placeItems: "center",
                    borderRadius: "999px",
                    cursor: "pointer",
                    padding: 0,
                    background: on ? "var(--vv-sunken)" : "transparent",
                    border: `1px solid ${on ? "var(--vv-border-strong)" : "transparent"}`,
                  }}
                >
                  <span
                    style={{
                      width: "13px",
                      height: "13px",
                      borderRadius: "999px",
                      display: "block",
                      background: entry.v.accent,
                      boxShadow: `inset 0 0 0 3px ${entry.v.bg}, 0 0 0 1px ${entry.v.borderStrong}`,
                    }}
                  />
                </button>
              );
            })}
          </div>
        </header>

        <main
          style={{
            flex: 1,
            padding: "20px",
            display: "flex",
            flexDirection: "column",
            gap: "16px",
            maxWidth: "1680px",
            width: "100%",
            margin: "0 auto",
          }}
        >
          {screen === "ingest" && <IngestPage {...shared} />}
          {screen === "match" && <MatchPage {...shared} handoff={handoff} />}
          {screen === "history" && <HistoryPage {...shared} onOpenMatch={openMatch} />}
          {screen === "corpus" && <CorpusPage {...shared} />}
        </main>

        <footer
          style={{
            padding: "14px 20px",
            borderTop: "1px solid var(--vv-border)",
            background: "var(--vv-surface)",
            display: "flex",
            alignItems: "center",
            justifyContent: "space-between",
            gap: "16px",
            flexWrap: "wrap",
          }}
        >
          <span style={{ fontSize: "11px", color: "var(--vv-faint)" }}>
            Similarity is reported, not judged. This screen shows what the corpus holds that looks
            closest; the call on what that means is yours.
          </span>
          <span style={{ fontSize: "11px", color: "var(--vv-faint)", fontFamily: MONO }}>
            {themeById(theme).name} · {connectionLabel}
          </span>
        </footer>
      </div>
    </div>
  );
}
