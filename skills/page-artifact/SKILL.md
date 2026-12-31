---
name: page-artifact
description: Build a general EN/TH HTML artifact page - report, plan, comparison, dashboard, summary or other one-off page - in the same theme, fonts and layout as the solution artifact, so every page looks like one family. Use whenever the user asks to make an artifact, page, report page, comparison page or dashboard without naming a more specific kind, or invokes /page-artifact. Not for app feature design (solution-artifact), upgrades and migrations (upgrade-artifact), dev-flow sign-off (signoff-artifact) or skill-eval results (skill-eval-artifact), and not for slides, documents, spreadsheets, apps or games.
---

# page-artifact

You write content as data; the shared theme does the styling. Never write new CSS or a new HTML page for these.

Script: `scripts/page_sync.py` (`validate`, `render`, `i18n-diff`). The clock is `../solution-artifact/shared/timing.py`. Both paths are relative to this file; you work in the user's project, so call them by their full path. Python 3.9+, stdlib only, no network. Examples: `examples/sample-report/page.json`, `examples/sample-dashboard/page.json`.

## Steps
1. Create `docs/pages/<slug>/page.json` (or in a folder the user names) with the schema, kind and tab ids. Then start the clock on that file: `timing.py start <page.json> <tab id>`; run `start` again with the next id when you move to another tab.
2. Fill in `page.json`: `{"schema": "page/1", "kind": "report|plan|comparison|dashboard", "title", "subtitle", "tabs": [{"id", "label", "blocks": []}]}`. The subtitle is the answer in one sentence. Use one tab unless readers need different parts at different times.
3. `i18n-diff`, then translate into `page.th.json` as `{key: {"source_hash", "text": {path: thai}}}`. Missing Thai is a warning, and the page shows English there.
4. `validate`, fix errors, then `render` (writes `build/page.html`).
5. `timing.py wait` when you hand it over, `timing.py stop` when the user is happy.
6. Publish with an adapter from `../solution-artifact/adapters/`: publish `build/page.html` as `index.html`, rendered with `--fonts google` for claude-ai. Reuse the same artifact when updating.

## Blocks
Every block takes an optional `title` and `source`.

| type | fields | use for |
|---|---|---|
| `text` | `body` (paragraphs, `- ` bullets) | explaining |
| `callout` | `tone` (info, good, warn, bad), `body` | the one thing not to miss |
| `stats` | `items[] {value, label, tone?}` | two to five headline numbers |
| `cards` | `items[] {title, body, tag?}` | parallel ideas |
| `table` | `caption`, `columns[]`, `rows[][]`; a cell is text or `{text, status: ok, warn or bad}` | facts to look up |
| `bars` | `caption`, `unit?`, `items[] {label, value}` | comparing amounts of one measure |
| `steps` | `items[] {title, body?, status?: done, doing or todo}` | an order of work |
| `compare` | `caption`, `options[] {name, why, chosen?}`, `criteria[] {criterion, values[]}` | choosing; rejected options stay visible with the reason |
| `diagram` | `src`, `caption` | structure or flow, drawn with the `diagram-design` skill |

Numbers in `stats` and `bars` need a `source` (where from, which date). Never make up a number to fill a block. If the content needs a chart this list lacks, use the `dataviz` skill to draw an SVG in the theme's colours and add it as a `diagram`.

Before the user shares the page, remind them to check it for secrets and internal names.
