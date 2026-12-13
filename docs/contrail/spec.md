# Flight Finder portal on Contrail

Status: implemented. The portal now uses **Contrail Web 1.3.2**, the
product language of Contrail for browser products (`cw-*` patterns: top bar,
query bar, results with a sticky filter column and drawer, result cards,
pagination, states). The first migration used Contrail App 1.2.0: sections 3
and 4 below describe that first layout and are kept as history; the goals,
installation contract, constraints and acceptance criteria still apply.
Scope: the web portal only (`templates/weekends.html`, `static/weekends.css`,
`static/weekends.js`, one static route in `app.py`). The mobile app, the PDF,
the API, the engine and the database are out of scope and must not change.

## 1. Goals

1. The portal looks and behaves like a **Contrail App** product: Figtree,
   semantic tokens only, capsule controls, concentric radii, numbers lead,
   status in words + colour on text, light / dark / contrast-more.
2. The screen is **recomposed**, not re-skinned: a floating search panel next
   to the results on wide screens, a single column on phones, a quiet header,
   one primary action per view.
3. **Every existing feature keeps working** with the same API calls, the same
   request body and the same result logic.
4. Contrail is a **dependency**, not a copy: `@contrail/web` from GitHub
   Packages, served from `node_modules` by Flask.

## 2. Installation contract

- `package.json` depends on `@contrail/web` (`npm:@gzanee/contrail-web@^1.3.2`).
- `.npmrc` names the registry and reads `${NODE_AUTH_TOKEN}`; no token is
  written to any file. Installs run as
  `NODE_AUTH_TOKEN="$(gh auth token)" npm ci`. The launch script runs it on
  the first start and whenever the installed version differs from
  `package-lock.json`.
- Flask serves `node_modules/@contrail/web/dist` at `/contrail/<file>`; fonts
  resolve relative to `contrail.css`. `node_modules/` is git-ignored.
- The page loads `contrail-tokens.css`, `contrail.css`, `contrail-web.css`,
  `icons.js`, `contrail.js`, `contrail-web.js`, then `weekends.css` /
  `weekends.js`, and calls `Contrail.init(document)` and `ContrailWeb.init(document)`. `static/theme.js`
  applies the saved theme (light by default) before the first paint.

## 3. Screen composition

| Width | Layout |
|---|---|
| ≥ 1024 px | Two columns: search **panel** (`ct-sheet`, panel width token, sticky, own scroll, pinned search button) and the **content** column (empty state, progress, results). |
| 600–1023 px | One centred column. The panel is a full-width sheet; after a search it collapses into a summary with “Edit search”. |
| < 600 px | Same as tablet, edge insets from tokens, trip cards stack the price under the flights. |

Panel: sheet header (title “Flight Finder”, subtitle, IT/EN switch, restart
action) → trip type and date mode (segmented controls) → presets (chips) →
route card (From / To with icons, airport chips, autocomplete menu, Anywhere
switch) → dates → days and time windows (day chips, time inputs) → nights
(steppers) → travelers (disclosure with steppers and selects) → budget and
stops → more filters (disclosure) → sticky footer with error callout and the
primary “Search flights” button.

Content column, before any search: hero empty state (former hero title,
lead and the three selling points as an inset list) and the legal note.
During and after a search: progress card → results header (count, note,
sort) → filter card → highlights (three outlined cards, numbers lead) →
“how we pick” disclosure → price calendar disclosure → view chips (by
destination / all flights), back, PDF → destination cards or trip cards →
pagination.

## 4. Component mapping

| Portal element | Contrail |
|---|---|
| Header, brand, language, restart | `ct-sheet-header`, small capsule switch, `ct-button--sm` |
| Trip type, date mode | `ct-segmented` (radios over the hidden selects) |
| Presets | `ct-chip` with icon |
| Airport tokens | `ct-chip ct-chip--input` + `ct-tag` for the IATA code |
| Autocomplete | `ct-menu` + `ct-menu__item` rows (listbox semantics kept) |
| Anywhere | `ct-toggle` in `ct-choice` |
| Selects | `ct-select ct-select--block` / capsule `ct-select` for sort |
| Text, number, date, time fields | `ct-textfield`, `ct-form-item`, `ct-time-input` |
| Steppers (travelers, nights) | `ct-stepper` around the existing number inputs |
| Day of week | `ct-chip` driven by a hidden checkbox |
| Travelers, more filters, how we pick, calendar, exclusions | `ct-disclosure` |
| Checkboxes | `ct-check` in `ct-choice` |
| Errors, issues, notices | `ct-callout` (danger / warning / info) |
| Progress | native `<progress>` styled with progress tokens + `ct-spinner` |
| Highlights, destinations, trips | `ct-card--outlined` (+ `--interactive`), `ct-stat`, `ct-badge` |
| Airline logo | `ct-avatar` with initials fallback |
| View switch | `ct-chip` with `aria-pressed` |
| Buttons and links | `ct-button` (primary only for Search and Download), `ct-link` |
| Empty and searching states | `ct-empty` (+ `ct-spinner--lg`) |
| PDF dialog | `ct-dialog` |
| Legal footer | footnote with info icon |

Known gaps (composed from existing parts, no new visual values):
price calendar with a value per day, airport autocomplete, pagination,
checkbox-driven chips, styled native `<progress>`.

## 5. Constraints

- No change to API routes, request/response shapes, engine, jobs, database,
  PDF, translations logic or navigation (`/`, `?ricerca=`, `?lang=`).
- `weekends.js` keeps every id, query, fetch and state variable. Only markup
  strings, class names and purely visual handlers change.
- Every visible template string goes through `tr(it, en)`.
- Tokens only in `weekends.css`: no hex/rgb colours, no raw font settings,
  radii, shadows or durations. Layout widths come from grid tokens; media
  query breakpoints are Contrail’s (600 / 1024).

## 6. Acceptance criteria

1. `pytest` passes (178 tests at the start of the work) and `ruff check` is clean.
2. Every form control still feeds `values()`; a search can be planned and
   started; a saved search restores the form (`restoreForm`).
3. Interactions work: segmented controls, presets, airport autocomplete
   (keyboard: arrows, Enter, Escape, Backspace), country destinations,
   Anywhere, travelers steppers and summary, nights steppers, more filters,
   result filters (debounced), exclusions, reset, sort, views, destination
   drill-down and back, highlights focus a trip, calendar, pagination,
   recheck, PDF dialog, language switch keeping `?ricerca=`, restart.
4. Layout is correct at 390, 820 and 1440 px, in light and dark mode, with no
   horizontal scroll.
5. axe-core reports no serious or critical violations at 390 and 1440 px in
   light and dark, before and after a search.
6. Before/after screenshots are produced for the same saved search.
