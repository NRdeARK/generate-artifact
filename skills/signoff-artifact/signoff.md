# signoff/1 reference

The Owner-facing summary is `dev-flow/docs/signoff-contract.md`. This file is the validator's own reference and must match `scripts/signoff_sync.py`. The script is the source of truth.

A sign-off page is for finished work, for the person who signs it off. It answers three questions: what changed in each repo (in words), what each use case does in every scenario (with proof), and what was left for later on purpose (including any non-blocking concern from the pre-sign-off lens checklist). Process noise (commit tables, test-name lists, review rounds, unfinished checks, lens tabs) does not belong here.

## Top level
`schema` (`signoff/1`), `generated_at`, `work`, `summary`, `use_cases[]`, `deferred[]`, optional `skill_eval`. All lists are required (they may be empty, except where noted).

| Object | Fields |
|---|---|
| `work` | `slug`, `title`, `branch`, `verdict`, `repos[]` (at least one) |
| `work.repos[]` | `name` (unique), `summary` (plain words: what was built or changed), optional `branch`, `highlights[]` (key areas, strings), `unit_tests` `{passed, total}` |
| `summary` | `goal`, `outcome` |
| `use_cases[]` | `id` (unique), `title`, `summary`, `scenarios[]` (at least one) |
| `scenarios[]` | `id` (unique in the use case), `kind`, `title`, `narrative`, and at least one of `screenshots[]`, `diagram`, `trace` |
| `screenshots[]` | `src`, `caption`, `viewport` (free text such as `Desktop 1280px`; desktop by default — omit phone/mobile screenshots unless the user asks for them) |
| `diagram` | `src`, `caption` (an SVG flow diagram made with the `diagram-design` skill, or any allowed image) |
| `trace` | optional `title`, `steps[]` (at least one) `{kind, label, detail?, from?, to?, result?, pair?, passed?, screenshot?}`. Rendered as a single-column step-by-step E2E walkthrough (`1`, `2`, `3`...), with any step-attached `screenshot` (`{src, caption, viewport}`) shown full-width right inside that step, `assertion` steps rendered under **Verified** below the steps, and `detail` payloads behind a collapsed "Show raw payloads" disclosure (opened when printing). `from`, `to`, `result` and `detail` are never translated |
| `deferred[]` | `item`, `reason`, optional `revisit` (what would bring it back). Also holds any non-blocking concern from the pre-sign-off lens checklist |
| `skill_eval` | `skill_name`, `mode`, `reference`, `gate_verdict`, `arms[]` (strings or objects), `results_link`, optional `fallback_note` |

## Enums
- `work.verdict`: `ready`, `changes-needed`, `blocked`
- scenario `kind`: `good`, `bad`, `edge`
- trace step `kind`: `action` (user UI action), `request`, `call`, `command` (sent out), `response`, `output`, `assertion` (came back), `note`
- `skill_eval.mode`: `new`, `update`; `gate_verdict`: `pass`, `block`
- `inconclusive` is **not** a value anywhere. It is rejected (`inconclusive-not-allowed`).

## Findings by code
| Code | Severity | Meaning |
|---|---|---|
| `bad-schema`, `missing-field`, `bad-shape`, `bad-status` | error | wrong id, absent field, wrong type, value outside the enum |
| `inconclusive-not-allowed` | error | an `inconclusive` status. Unfinished work blocks sign-off: run the check, or defer it under `deferred` with a reason |
| `removed-section`, `removed-field` | error | content that does not belong on the sign-off page: `lenses`, `review_rounds`, `inconclusive_checks`, `open_items`, `out_of_scope`, use-case `tests` / `commits` / `review_verdict`, repo `commits`, `work.scope_links`, `summary.highlight` |
| `duplicate-id` | error | repeated use-case id, scenario id (within a use case) or repo name |
| `no-evidence` | error | a scenario has no screenshot, no diagram and no trace steps |
| `bad-pair` | error | `pair: true` on a step that is not a `response` / `output` right after a `request` / `call` / `command` |
| `bad-link` | error | not an https URL and not a workspace-confined relative path (`..`, absolute, drive letter, backslash, scheme such as `javascript:`, credentials, port). Never rendered as a link |
| `bad-media` | error | a screenshot or diagram path that is unsafe (same rules as `bad-link`, https not allowed), has an extension other than `.png .jpg .jpeg .webp .svg`, is not valid content for its extension, or is an SVG that cannot be used (not an SVG, DOCTYPE/ENTITY, no viewBox) |
| `media-missing`, `media-too-large` | error | the file does not exist (media is embedded, so it must), or is over 3 MB |
| `svg-sanitized` | warning | an SVG held scripts, event handlers, external references or other disallowed parts; they are stripped when the page is built |
| `ready-with-failing-tests` | warning | `work.verdict` is `ready` while a repo reports `passed < total` |
| `fallback-note-missing` | warning | `skill_eval.results_link` is a workspace file but `fallback_note` is blank |
| `th-missing`, `th-stale` | warning | Thai absent or out of date in `<stem>.th.json` |
| `link-missing` | info | a relative link target does not exist yet (shown, never counted) |

## Rendering
- Two in-page tabs: `#overview`, `#usecases`.
- Overview: hero (title, goal, outcome, verdict pill), one card per repo (summary, key areas, one quiet unit-test line), deferred items / concerns, optional skill-eval card.
- Use cases: a sticky collapsible side index (starts collapsed for full-width visuals; both hover and click open the exact same dedicated sidebar column — hover closes on mouse-out, click pins/unpins) and, per use case, a single-column step-by-step E2E walkthrough per scenario: flow diagram expanded at the top (collapsible), numbered steps (`1`, `2`, `3`...) each carrying its own full-width desktop screenshot and collapsed raw payload disclosure, followed by **Verified** pass/fail checks (collapsed disclosures auto-expand on print). Images are embedded (a raster is wrapped in an inline SVG; an SVG is sanitized and its ids are made unique), and every image opens in the shared zoom viewer.
- Status is a small shape plus a word (circle pass, diamond concern, square block), so colour is never the only cue.
- `@media print` shows both tabs and expands raw trace payloads.
- Relative links are written relative to the output folder.

## Media rules
- **Diagrams: use the `diagram-design` skill** (`diagram-design:diagram-design` in Claude Code) for every flow, sequence or architecture diagram. Never hand-draw SVGs. Selection criteria: **flow diagram** for branching, conditions, or data transformations; **sequence diagram** for time-ordered handshakes across 3+ actors/services (async jobs, webhooks, auth, retries); **no diagram** for simple 1–2 hop cases where the step-by-step walkthrough is enough. Export a self-contained, sanitized SVG (viewBox, no scripts, no external references; same rule as `skills/solution-artifact/SKILL.md`), Anthropic warm palette (paper `#FAF9F5`), text at 11px or more, every arrow labelled. It must pass `validate` with no `svg-sanitized` warning.
- **Screenshots: prefer `.webp`** (lossy VP8 for UI, lossless VP8L for flat captures; VP8X also accepted). It keeps the embedded base64 HTML small. `.png` and `.jpg` are still accepted.

## Thai file
`<stem>.th.json`: `{key: {source_hash, text: {path: thai}}}`. Keys: `work`, `summary`, `repo.<name>`, `uc.<id>`, `deferred`, `skill_eval`. Ids, names, statuses, verdicts, viewports, paths and trace `detail`/`from`/`to`/`result` are never translated. Use `i18n-diff` for the exact keys, hashes and English text.
