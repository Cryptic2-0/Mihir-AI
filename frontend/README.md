# Image Matcher — frontend

React + Vite UI for the two APIs. Ported from the Claude Design source
`Image Matcher.dc.html` ("Industry" design system).

```bash
npm install
npm run dev       # http://localhost:5173
```

The FastAPI service must be running on `http://127.0.0.1:8000` (it already
allows cross-origin requests). Point elsewhere with `.env`:

```
VITE_API_BASE=http://127.0.0.1:8000/api/v1
```

## What it does

Two pages. Ingestion and retrieval never happen in the same request, so the
corpus only grows when you meant it to.

| Page | Calls | Writes to the index |
| --- | --- | --- |
| **Upload** | `POST /images` (one file) or `POST /images/batch` (several) | yes — that is the point |
| **Check** | `POST /match` per file, with `store_query=false` | no |

**Upload** embeds every file picked and prints one card per result: the
thumbnail, the `image_id`, the vector width, and the stored link. Failures keep
their place in the grid with the API's reason.

**Check** matches each file against the database and writes nothing — not the
vector, not even the file. The submitted image is previewed from a local object
URL, next to the closest stored image with its cosine score and link, plus as
many runner-ups as the *Runner-ups* box asks for. A hit at or above 0.99 is
tagged **Already in the database**: perfect matches are shown, not hidden.

Clearing the index has no page; call `DELETE /images?confirm=DELETE` directly.

## Layout

```
index.html                    Vite entry
src/main.jsx                  Mounts <App>, imports both stylesheets
src/App.jsx                   Shell — masthead and the two-page switch
src/pages/UploadPage.jsx      Page 1 — embed and index
src/pages/CheckPage.jsx       Page 2 — match, read-only
src/components/Bits.jsx       Shared frame/link pieces + usePreviews()
src/api.js                    postForm(): multipart POST + FastAPI `detail` errors
src/styles/design-system.css  "Industry" tokens and classes, copied verbatim
src/styles/app.css            Screen styles (the design's <helmet> block + layout)
```

`design-system.css` is a vendored copy of the design project's stylesheet — edit
it only to re-sync with that project. Screen-specific rules belong in `app.css`,
which loads second and therefore wins.
