# Visit Verification — frontend

React + Vite + Tailwind v4 UI over the two main APIs. It runs the same
shadcn-style design system as the CRM console (`buildyn-crm-panel`), down to the
six palettes, so the two products read as one product.

```bash
npm install
npm run dev       # http://localhost:5173
```

The FastAPI service must be running on `http://127.0.0.1:8000` (it already
allows cross-origin requests). Point elsewhere either in the rail's **Fraud API**
box — which persists — or with `.env`:

```
VITE_API_BASE=http://127.0.0.1:8000
```

The origin, not the `/api/v1` prefix. A pasted `.../api/v1` is trimmed, so
both work.

## The eight screens

| Screen | Calls | Writes to the index |
| --- | --- | --- |
| **Match** | `POST /main/match` | no, unless *Index this query* is ticked |
| **Side by side** | `POST /area/search`, `POST /compare` | only when *Add all* is pressed |
| **Verdict** | `GET /compare`, `DELETE /compare/{id}` | no — and it spends nothing either |
| **Auto watch** | `POST /auto/start`, `POST /auto/stop`, `GET /auto/status`, `GET /auto/runs` | yes — every upload it picks up |
| **Decoy upload** | `POST /decoy/uploads`, `GET /decoy/uploads`, `DELETE /decoy/uploads` | yes — once the watcher reaches the row |
| **Ingest check** | `GET /main/db/links`, `POST /main/db/check`, `POST /main/match` | yes — after each image's own search |
| **Fraud results** | `GET /main/matches` | no |
| **Corpus** | `GET /main/corpus` | no |

They are listed here in the order the rail lists them, which is the order they
are meant to be read in: Match asks about one photograph, Side by side asks about
a place, Verdict is where the second one's decisions land, and Auto watch is that
same pipeline with nobody pressing the button.

**Verdict** is where Side by side's and Auto watch's decisions land. It shows two things and
nothing else: the end result — the two photographs, the word, the percentage —
and how it was reached: when, how long it took, what it cost, which bar the word
turned on, and what the visit table says about when and where the two were taken.
No image ids, no vector widths, and none of the 55 metafields the Side by side
table shows under its own pictures. Those played no part in the verdict — it is a
similarity between two stored readings — so putting them beside it would imply
they voted. The API sends only those fields, so this is a payload built for a
screen rather than a screen hiding a payload.

**Side by side** calls that same endpoint with those same three fields, and is the
other half of the pair rather than a replacement for it. It starts from a *place*
rather than a photograph — a dealer number and a distance in metres — and shows
none of the instrumentation `POST /area/search` returns: no milliseconds, no ids,
no routes, because the decision it exists for (*is that the same photograph or
not?*) is made with the eyes, and every technical figure on the page is one more
thing between the reviewer and the two pictures. The counts stay, because "the
photos near this dealer" and
"the photos near this dealer we have already added" are different claims; so does
the price, because money is the one number a reviewer is being asked to approve.
Under them sit two photographs at a size you can judge and one row per photograph
with everything `dealerhistory` knows about it — and the pictures in that table are
the control: press one and it goes up into the bar.

It is also the only screen that sets `concurrency`, the area search's per-request
lane count, because it is the screen on which somebody will add a whole circle: one
at a time, a hundred photographs is a hundred sequential S3 downloads before they
are ever model calls. The field warns about the one interaction that runs opposite
to the obvious guess — the ceiling has to reserve every lane's worst case at the
same time, so a ceiling set too low finishes *fewer* photographs the more lanes it
is given — and names the figure to raise it to.

**Auto watch** runs Side by side's pipeline with nobody pressing the button: every
new visit photograph is picked up as it is filed, compared against everything
inside its circle, and judged. It sits *after* Verdict in the rail rather than
leading it, and that placement is an argument — a reviewer who has not seen a
verdict made by hand has no way to judge a hundred made without one. `POST
/auto/stop` is a stop and not a cancel: an upload halfway through has already paid
for its embeddings, so it is allowed to finish and record. `GET /auto/runs` is one
row per **upload**, not per verdict, and `comparison_ids` is the join that puts
those findings on the Verdict screen beside the hand-made ones.

**Decoy upload** is the half of Auto watch that could not otherwise exist. That
screen picks up visit photographs as the CRM files them, and the CRM files them
when a field user logs a visit — which nobody here can make happen, holding
read-only access to somebody else's table. So on a quiet afternoon Auto watch
sits on "waiting for the first upload" and there is nothing on it to tell a
watcher working perfectly from one that is broken. This screen files a link into
a stand-in table the service owns, and the watcher is pointed at that instead.

**Only the arrival is staged.** The circle drawn round the photograph, the
photographs actually filed near it, the comparison and the verdict are the
ordinary pipeline — so a real visit link in gives a real finding out, on the
Verdict screen beside every other one. Filing costs nothing; the money is spent
when the watcher reaches the row, which is why *Start watching it* is a switch
and not an assumption.

**Ingest check** and **Fraud results** are one pair. The first takes a window of
visit links — or one single link — and asks the corpus what it already holds for
each; `POST /main/db/check` is the batch form of the match and runs the
single-image check per link. The window comes from `GET /main/db/links`, which
prices it with the same code the `max-cost` ceiling then enforces, so the number
shown before the run and the number spent during it cannot drift apart.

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

**Corpus** counts what the index holds and splits the bill four ways. Every
number is the API's; nothing is computed here.

## Layout

```
index.html                     Vite entry; loads IBM Plex Mono, restores dark mode pre-paint
src/main.jsx                   Mounts <App> inside <ThemeProvider>, imports index.css
src/index.css                  The tokens, the @theme mapping, and the three custom utilities
src/App.jsx                    Shell — the rail, the page heading, the screen switch
src/context/ThemeContext.jsx   The six palettes, and light or dark. The only file with a hex in it.
src/api.js                     Every call, and FastAPI `detail` errors surfaced verbatim
src/lib/fields.js              Which columns exist, in which group, under which label
src/lib/format.js              One stored value → one cell of text. Nulls are em dashes.
src/components/ui.jsx          Section, Field, Stat, Toggle, badges, image frames, candidate tiles
src/components/Sidebar.jsx     The CRM rail — the panel's sections, ours, the API box, the palettes
src/components/DataTable.jsx   The table every screen shares
src/components/DealerPicker.jsx  Pick a dealer by kind and name rather than by number
src/components/FieldPicker.jsx   Which of the 55 metafields the table shows
src/components/JudgementPanel.jsx  One verdict — the two pictures, the word, how it was reached
src/pages/MatchPage.jsx        Match — one link, every candidate, 55 metafields
src/pages/SideBySidePage.jsx   Side by side — a dealer and a radius, two pictures, one table
src/pages/VerdictPage.jsx      Verdict — what was decided about a pair, and how
src/pages/AutoWatchPage.jsx    Auto watch — the same pipeline, unattended
src/pages/DecoyPage.jsx        Decoy upload — make a photo arrive, so the watcher has work
src/pages/IngestCheckPage.jsx  Ingest check — a window of links, asked rather than added
src/pages/FraudResultsPage.jsx Fraud results — what those checks found, banded
src/pages/CorpusPage.jsx       Corpus — what the index holds and what it cost
```

## The palette

One neutral grey scale carries the whole interface, and exactly two colours mean
something: `primary` is the action to take and the one thing on a screen worth
finding, `destructive` is a genuine fault. Nothing else gets a hue — a verdict is
told apart by fill or weight. Four tinted badges competing on one table row made
every one of them look like a warning, and none of them were.

Six palettes are switchable from the foot of the rail, the same six the CRM console ships:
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
