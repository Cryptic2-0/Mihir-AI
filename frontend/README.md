# Visit Verification — frontend

React + Vite UI over the two main APIs. Ported from the Claude Design source
`Visit Verification.dc.html`.

```bash
npm install
npm run dev       # http://localhost:5173
```

The FastAPI service must be running on `http://127.0.0.1:8000` (it already
allows cross-origin requests). Point elsewhere either in the header's **API**
box — which persists — or with `.env`:

```
VITE_API_BASE=http://127.0.0.1:8000
```

The origin, not the `/api/v1` prefix. A pasted `.../api/v1` is trimmed, so
both work.

## The four screens

| Screen | Calls | Writes to the index |
| --- | --- | --- |
| **Ingest** | `GET /main/db/links`, `POST /main/db/ingest`, `POST /main/ingest`, `GET /main/urls` | yes — that is the point |
| **Match** | `POST /main/match` | no, unless *Index this query* is ticked |
| **History** | `GET /main/matches` | no |
| **Corpus** | `GET /main/corpus` | no |

**Ingest** has two modes over one panel of options. *Ingest all* reads
`dealerhistory.selfieimage_s3` through the API's visit-database route, narrowed
by date range and `post_user`; *Ingest single* posts one link. The estimate
above the button comes from `GET /main/db/links`, which prices the window with
the same code the `max-cost` ceiling then enforces — so the number shown before
the run and the number spent during it cannot drift apart. *Dry run* prices
without fetching anything. *Reset the index first* asks you to type `DELETE`.

**Match** reports a similarity; it does not return a verdict. The headline is
the closest score, the rail is every candidate, and the table underneath is the
argument: all 55 metafields from `app/core/image_fields.py` are available as
columns, the query is the pinned first row, and a value differing from the
query's is marked with an accent rule — never recoloured, because red already
means "duplicate" everywhere else in this app.

**History** folds `matches.csv` from one row per candidate to one row per
check. A match writes nothing to Pinecone, so that log is the only record it
happened. Click a row to reopen the check on the Match screen.

**Corpus** counts what the index holds and splits the bill four ways. Every
number is the API's; nothing is computed here.

## Layout

```
index.html                    Vite entry; loads IBM Plex Sans/Mono
src/main.jsx                  Mounts <App>, imports app.css
src/App.jsx                   Shell — header, theme switch, API box, screen switch
src/theme.js                  The five themes. The only file with a hex in it.
src/api.js                    Every call, and FastAPI `detail` errors surfaced verbatim
src/lib/fields.js             Which columns exist, in which group, under which label
src/lib/format.js             One stored value → one cell of text. Nulls are em dashes.
src/components/Bits.jsx       Section, Field, Stat, Toggle, badges, image frames
src/components/DataTable.jsx  The table all three screens share
src/pages/IngestPage.jsx      Screen 1
src/pages/MatchPage.jsx       Screen 2
src/pages/HistoryPage.jsx     Screen 3
src/pages/CorpusPage.jsx      Screen 4
src/styles/app.css            Base layer + the three fixed verdict colours
```

## Themes

Five are shipped and switchable from the header: **Mill**, **Foundry**,
**Ledger**, **Survey**, **Signal**. The choice has not been made. Nothing
outside `theme.js` and the verdict block in `app.css` names a colour, so
picking one is deleting four objects from an array, and reskinning to Shyam
Steel brand colours later is an edit to one file.
