import { useCallback, useEffect, useRef, useState } from "react";
import {
  HiArrowUpTray,
  HiCircleStack,
  HiClock,
  HiMagnifyingGlass,
  HiSignal,
} from "react-icons/hi2";

import CorpusPage from "./pages/CorpusPage.jsx";
import HistoryPage from "./pages/HistoryPage.jsx";
import IngestPage from "./pages/IngestPage.jsx";
import MatchPage from "./pages/MatchPage.jsx";
import { DEFAULT_BASE, getStats } from "./api.js";
import { DEFAULT_THEME, themeVars } from "./theme.js";

const SCREENS = [
  { id: "match",   label: "Match",   icon: HiMagnifyingGlass },
  { id: "ingest",  label: "Ingest",  icon: HiArrowUpTray },
  { id: "history", label: "History", icon: HiClock },
  { id: "corpus",  label: "Corpus",  icon: HiCircleStack },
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
  const [screen, setScreen] = useState("match");
  const [baseUrl, setBaseUrl] = useState(saved.baseUrl || DEFAULT_BASE);
  const [connection, setConnection] = useState("checking");
  const [revision, setRevision] = useState(0);
  const changed = useCallback(() => setRevision((n) => n + 1), []);
  const [handoff, setHandoff] = useState(null);

  useEffect(() => {
    window.localStorage.setItem(STORAGE_KEY, JSON.stringify({ baseUrl }));
  }, [baseUrl]);

  useEffect(() => {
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
  const connLabel = connection === "checking" ? "Checking…" : live ? "Live" : "Offline";

  const openMatch = useCallback((url) => {
    setHandoff({ url, at: Date.now() });
    setScreen("match");
  }, []);

  const shared = { baseUrl, live, onChanged: changed, revision };
  const currentScreen = SCREENS.find((s) => s.id === screen);

  return (
    <div
      style={themeVars(DEFAULT_THEME)}
      className="flex h-screen bg-slate-50 text-slate-900 antialiased"
    >
      {/* ── Sidebar ─────────────────────────────────────────────── */}
      <aside className="w-64 bg-white border-r border-slate-200 flex flex-col h-screen sticky top-0 shrink-0 overflow-y-auto">
        {/* Logo */}
        <div className="px-5 py-5 border-b border-slate-100">
          <div className="flex items-center gap-3">
            <span
              style={{
                width: 38,
                height: 38,
                borderRadius: 10,
                background: "linear-gradient(135deg, #ea580c, #f97316)",
                display: "grid",
                placeItems: "center",
                fontSize: 13,
                fontWeight: 700,
                color: "#fff",
                flexShrink: 0,
                letterSpacing: ".01em",
              }}
            >
              VV
            </span>
            <div>
              <div className="text-sm font-bold text-slate-900 leading-tight">Visit Verify</div>
              <div className="text-xs text-slate-400 leading-tight mt-0.5">Image Analysis</div>
            </div>
          </div>
        </div>

        {/* Nav */}
        <nav className="flex-1 px-3 py-4 space-y-0.5">
          {SCREENS.map((entry) => {
            const on = entry.id === screen;
            const Icon = entry.icon;
            return (
              <button
                key={entry.id}
                type="button"
                onClick={() => setScreen(entry.id)}
                className="w-full flex items-center gap-3 px-3 py-2.5 rounded-xl text-sm transition-colors"
                style={
                  on
                    ? { background: "#fff7ed", color: "#ea580c", fontWeight: 600 }
                    : { color: "#64748b", fontWeight: 500 }
                }
              >
                <Icon size={18} />
                {entry.label}
              </button>
            );
          })}
        </nav>

        {/* API URL */}
        <div className="px-4 py-4 border-t border-slate-100">
          <label className="block text-xs font-semibold text-slate-400 uppercase tracking-wider mb-1.5">
            API
          </label>
          <input
            value={baseUrl}
            onChange={(e) => setBaseUrl(e.target.value)}
            spellCheck="false"
            placeholder="http://localhost:8000"
            className="w-full border border-slate-200 rounded-lg px-3 py-1.5 text-xs font-mono text-slate-700 focus:outline-none focus:ring-2 focus:ring-amber-500/20 focus:border-amber-500 bg-white"
          />
          <div className="flex items-center gap-1.5 mt-2">
            <span
              className="inline-block w-2 h-2 rounded-full shrink-0"
              style={{ background: live ? "#10b981" : connection === "checking" ? "#f59e0b" : "#94a3b8" }}
            />
            <span className="text-xs text-slate-400">{connLabel}</span>
          </div>
        </div>
      </aside>

      {/* ── Main area ────────────────────────────────────────────── */}
      <div className="flex-1 flex flex-col min-w-0 overflow-hidden">
        {/* Top bar */}
        <header className="h-14 bg-white border-b border-slate-200 flex items-center px-6 gap-4 shrink-0 sticky top-0 z-20">
          <h1 className="text-base font-semibold text-slate-900">{currentScreen?.label}</h1>
          <span className="flex-1" />
          <span
            className="inline-flex items-center gap-1.5 h-6 px-2.5 rounded-full text-xs font-medium shrink-0"
            style={
              live
                ? { background: "#ecfdf5", color: "#059669", border: "1px solid #a7f3d0" }
                : connection === "checking"
                  ? { background: "#fffbeb", color: "#b45309", border: "1px solid #fde68a" }
                  : { background: "#f8fafc", color: "#94a3b8", border: "1px solid #e2e8f0" }
            }
          >
            <HiSignal size={12} />
            {connLabel}
          </span>
        </header>

        {/* Page content */}
        <main
          className="flex-1 overflow-auto p-6"
          style={{ background: "var(--vv-bg)" }}
        >
          {screen === "ingest"  && <IngestPage  {...shared} />}
          {screen === "match"   && <MatchPage   {...shared} handoff={handoff} />}
          {screen === "history" && <HistoryPage {...shared} onOpenMatch={openMatch} />}
          {screen === "corpus"  && <CorpusPage  {...shared} />}
        </main>
      </div>
    </div>
  );
}
