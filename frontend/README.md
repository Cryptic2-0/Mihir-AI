# Visit Verification — frontend

React + Vite + Tailwind v4 UI over the two main APIs. It runs the same
shadcn-style design system as the CRM console (`buildyn-crm-panel`), down to the
six palettes, so the two products read as one product.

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

## The six screens

| Screen | Calls | Writes to the index |
| --- | --- | --- |
| **Ingest** | `GET /main/db/links`, `POST /main/db/ingest`, `POST /main/ingest`, `GET /main/urls` | yes — that is the point |
| **Ingest check** | `GET /main/db/links`, `POST /main/db/check`, `POST /main/match` | yes — after each image's own search |
| **Fraud results** | `GET /main/matches` | no |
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

**Ingest check** and **Fraud results** are one pair. The first takes *Ingest's own
input* — the same window, or the same single link — and asks the corpus what it
already holds for each; `POST /main/db/check` is the batch form of the match and
runs the single-image check per link.

**It checks, and then it saves — in that order, and the order is the design.** A
run writes three things at three different moments, and each has its own tile so
they can never quietly disagree: the *image file* the moment the link downloads
(*Saved to disk* · `store_files`, on by default here, because those S3 links
expire and a flagged row opened next month needs a picture behind it); the
*Pinecone vectors* after that image's own search (*Indexed* · `index`, which is
what makes the check cumulative — an image nothing was compared against leaves
the corpus empty and every later window comes back clean too); and the *match log
row* last of all, after the run has also been compared against itself, so the
recorded verdict is the one the reviewer was actually shown. Indexing after the
search rather than before it is what stops an image being its own match at 1.0,
and it is why a same-window reuse is reported as `batch` and not as a corpus hit
against a vector written seconds earlier.

A repeated URL is not
re-checked: the same link twice in a window, or one the URL log has already seen,
comes back as a `skipped` row that cost nothing, and it is shown rather than
dropped because "40 of these were ignored" is a fact about the run. The second
screen reads the answers back out of `image_matches` and bands each check against
*its own* recorded `threshold` — **flagged** at or above the bar, **near** within
0.05 below it, **clear** further down — so runs decided at different bars are
comparable in one table. It opens scoped to the run that just finished, by the
`match_ids` that run returned.

**Match** reports a similarity; it does not return a verdict. The headline is
the closest score, the rail is every candidate, and the table underneath is the
argument: all 55 metafields from `app/core/image_fields.py` are available as
columns, the query is the pinned first row, and a value differing from the
query's is marked with an inset rule in the primary — never recoloured, because
the app has one accent and red is reserved for a genuine fault.

It also does not pay twice for the same link. *Reuse an answer already on file*
(`reuse_recorded`, on by default) has the server look the URL up in the match log
before it downloads anything, and hand back the recorded candidates when that
answer still applies — free, and marked on screen with the date it was actually
produced, because a reviewer reading a score has to know whether it was measured
just now. It only applies while it is still true: a recorded *match* is always
reusable, but a recorded *not found* is re-checked as soon as the corpus has
grown, since clean-last-week is not clean-now and that gap is the whole fraud.
Ticking *Index this query* overrides it — indexing is a write, so it always runs.

**History** folds `image_matches` from one row per candidate to one row per
check. A match writes nothing to Pinecone, so that log is the only record it
happened. Click a row to reopen the check on the Match screen.

**Corpus** counts what the index holds and splits the bill four ways. Every
number is the API's; nothing is computed here.

## Layout

```
index.html                     Vite entry; loads IBM Plex Mono, restores dark mode pre-paint
src/main.jsx                   Mounts <App> inside <ThemeProvider>, imports index.css
src/index.css                  The tokens, the @theme mapping, and the three custom utilities
src/App.jsx                    Shell — header, palette switch, API box, screen switch
src/context/ThemeContext.jsx   The six palettes, and light or dark. The only file with a hex in it.
src/api.js                     Every call, and FastAPI `detail` errors surfaced verbatim
src/lib/fields.js              Which columns exist, in which group, under which label
src/lib/format.js              One stored value → one cell of text. Nulls are em dashes.
src/components/ui.jsx          Section, Field, Stat, Toggle, badges, image frames
src/components/DataTable.jsx   The table every screen shares
src/pages/IngestPage.jsx       Ingest — put a window of links into the corpus
src/pages/IngestCheckPage.jsx  Ingest check — the same input, asked instead of added
src/pages/FraudResultsPage.jsx Fraud results — what those checks found, banded
src/pages/MatchPage.jsx        Match — one link, every candidate, 55 metafields
src/pages/HistoryPage.jsx      Match history — the log, newest first
src/pages/CorpusPage.jsx       Corpus — what the index holds and what it cost
```

## The palette

One neutral grey scale carries the whole interface, and exactly two colours mean
something: `primary` is the action to take and the one thing on a screen worth
finding, `destructive` is a genuine fault. Nothing else gets a hue — a verdict is
told apart by fill or weight. Four tinted badges competing on one table row made
every one of them look like a warning, and none of them were.

Six palettes are switchable from the header, the same six the CRM console ships:
**Shyam Orange**, **Royal Blue**, **Emerald**, **Royal Violet**, **Rose Pink**,
**Slate Dark**. A palette sets `--primary` and its ring and nothing else, so the
switch repaints one colour and leaves the greys alone. Light and dark are a
separate toggle beside them.

`ThemeContext` writes those tokens as inline custom properties on `<html>`,
which beats both the `:root` and the `.dark` rule in `index.css`. That is on
purpose: one writer decides `--primary` from the palette and the mode together,
rather than two systems arguing about specificity. Button text is picked by WCAG
relative luminance rather than assumed to be white — all twelve fills clear
4.5:1.
