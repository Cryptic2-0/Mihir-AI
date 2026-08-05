import { useState } from "react";

import CheckPage from "./pages/CheckPage.jsx";
import UploadPage from "./pages/UploadPage.jsx";

const PAGES = [
  {
    id: "upload",
    label: "Upload",
    kicker: "Fig. 01 — Ingestion",
    title: "Upload & Embed",
  },
  {
    id: "check",
    label: "Check",
    kicker: "Fig. 02 — Retrieval",
    title: "Check Against Database",
  },
];

export default function App() {
  const [page, setPage] = useState("upload");
  const current = PAGES.find((entry) => entry.id === page);

  return (
    <div className="page">
      <div className="shell">
        <header className="masthead">
          <div className="kicker">{current.kicker}</div>
          <h1>{current.title}</h1>
        </header>

        <div className="tabs" role="tablist" aria-label="Page">
          {PAGES.map(({ id, label }) => (
            <button
              key={id}
              type="button"
              role="tab"
              className="tab"
              aria-selected={id === page}
              onClick={() => setPage(id)}
            >
              {label}
            </button>
          ))}
        </div>

        {/* Swapping pages unmounts the other one, so each starts clean. */}
        {page === "upload" ? <UploadPage /> : <CheckPage />}
      </div>
    </div>
  );
}
