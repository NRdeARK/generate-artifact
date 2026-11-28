# signoff/1 reference

The Owner-facing summary is `dev-flow/docs/signoff-contract.md`. This file is the validator's own reference and must match `scripts/signoff_sync.py`. The script is the source of truth.

A sign-off page is for finished work, for the person who signs it off. It answers four questions: what changed in each repo (in words), what each use case does in every scenario (with proof), how the work looks through five lenses, and what was left for later on purpose. Process noise (commit tables, test-name lists, review rounds, unfinished checks) does not belong here.

## Top level
`schema` (`signoff/1`), `generated_at`, `work`, `summary`, `use_cases[]`, `lenses`, `deferred[]`, optional `skill_eval`. All lists are required (they may be empty, except where noted).

| Object | Fields |
|---|---|
| `work` | `slug`, `title`, `branch`, `verdict`, `repos[]` (at least one) |
| `work.repos[]` | `name` (unique), `summary` (plain words: what was built or changed), optional `branch`, `highlights[]` (key areas, strings), `unit_tests` `{passed, total}` |
| `summary` | `goal`, `outcome` |
| `use_cases[]` | `id` (unique), `title`, `summary`, `scenarios[]` (at least one) |
| `scenarios[]` | `id` (unique in the use case), `kind`, `title`, `narrative`, and at least one of `screenshots[]`, `diagram`, `trace` |
| `screenshots[]`, `lenses.*.screenshots[]` | `src`, `caption`, `viewport` (free text such as `Desktop 1280px`, `Mobile 360px`) |
| `diagram` | `src`, `caption` (an SVG flow diagram made with the `diagram-design` skill, or any allowed image) |
| `trace` | optional `title`, `steps[]` (at least one) `{kind, label, detail?, from?, to?, result?, pair?, passed?}`. Rendered as a compact table (`#`, `From -> To`, `What` = `label`, `Result`) with `assertion` steps as pass/fail lines under it. `from`, `to` and `result` are short strings such as `Page`, `API`, `202 queued`; without them the cell falls back to the step `kind`. `pair: true` on a `response` / `output` step right after a `request` / `call` / `command` folds it into that row (its `result` fills the Result cell). `passed: false` on an `assertion` shows it as failed (default passed). `detail` is the raw payload (request, command, response, output), kept behind a collapsed "Show raw payloads" disclosure (opened when printing); `from`, `to`, `result` and `detail` are never translated |
| `lenses` | exactly `correctness`, `quality`, `fit`, `experience`, `responsibility`; each `{status, summary, highlights[], reason?, screenshots[]?}` |
| `lenses.*.highlights[]` | `title`, `detail`, optional `refs[]` (scenario ids as `UC-id/scenario-id`, for example `UC1/s1`) |
| `deferred[]` | `item`, `reason`, optional `revisit` (what would bring it back) |
| `skill_eval` | `skill_name`, `mode`, `reference`, `gate_verdict`, `arms[]` (strings or objects), `results_link`, optional `fallback_note` |

## Enums
- `work.verdict`: `ready`, `changes-needed`, `blocked`
- lens `status`: `pass`, `concern`, `n/a`
- scenario `kind`: `good`, `bad`, `edge`
- trace step `kind`: `request`, `call`, `command` (sent out), `response`, `output`, `assertion` (came back), `note`
- `skill_eval.mode`: `new`, `update`; `gate_verdict`: `pass`, `block`
- `inconclusive` is **not** a value anywhere. It is rejected (`inconclusive-not-allowed`).

## Findings by code
| Code | Severity | Meaning |
|---|---|---|
| `bad-schema`, `missing-field`, `bad-shape`, `bad-status` | error | wrong id, absent field, wrong type, value outside the enum |
| `inconclusive-not-allowed` | error | an `inconclusive` status. Unfinished work blocks sign-off: run the check, or defer it under `deferred` with a reason |
| `removed-section`, `removed-field` | error | v1 content that no longer belongs: `review_rounds`, `inconclusive_checks`, `open_items`, `out_of_scope`, use-case `tests` / `commits` / `review_verdict`, repo `commits`, `work.scope_links`, `summary.highlight` |
| `missing-lens`, `duplicate-lens`, `unknown-lens` | error | the five lenses must each appear exactly once |
| `na-no-reason` | error | `n/a` needs a non-blank `reason`; the reader sees it as the explanation |
| `duplicate-id` | error | repeated use-case id, scenario id (within a use case) or repo name |
| `no-evidence` | error | a scenario has no screenshot, no diagram and no trace steps |
| `bad-pair` | error | `pair: true` on a step that is not a `response` / `output` right after a `request` / `call` / `command` |
| `bad-ref` | error | a lens highlight `refs[]` entry is not an existing `UC-id/scenario-id` |
| `bad-link` | error | not an https URL and not a workspace-confined relative path (`..`, absolute, drive letter, backslash, scheme such as `javascript:`, credentials, port). Never rendered as a link |
| `bad-media` | error | a screenshot or diagram path that is unsafe (same rules as `bad-link`, https not allowed), has an extension other than `.png .jpg .jpeg .webp .svg`, is not valid content for its extension, or is an SVG that cannot be used (not an SVG, DOCTYPE/ENTITY, no viewBox) |
| `media-missing`, `media-too-large` | error | the file does not exist (media is embedded, so it must), or is over 3 MB |
| `svg-sanitized` | warning | an SVG held scripts, event handlers, external references or other disallowed parts; they are stripped when the page is built |
| `ready-with-failing-tests` | warning | `work.verdict` is `ready` while a repo reports `passed < total` |
| `fallback-note-missing` | warning | `skill_eval.results_link` is a workspace file but `fallback_note` is blank |
| `th-missing`, `th-stale` | warning | Thai absent or out of date in `<stem>.th.json` |
| `link-missing` | info | a relative link target does not exist yet (shown, never counted) |

## Rendering
- Three in-page tabs: `#overview`, `#usecases`, `#lenses`. The lenses tab has five pill sub-tabs; `experience` with status `n/a` is muted and shows its reason, never hidden.
- Overview: hero (title, goal, outcome, verdict pill), one card per repo (summary, key areas, one quiet unit-test line), deferred items.
- Use cases: a side index and, per use case, every scenario with its tag (good, bad, edge), narrative, screenshots (with a viewport badge), the flow diagram and the step trace. Images are embedded (a raster is wrapped in an inline SVG; an SVG is sanitized and its ids are made unique), and every image opens in the shared zoom viewer.
- Lenses: question, status pill, assessment, evidence cards (linking to scenarios), screenshots (experience) and, for quality, the per-repo unit-test line.
- Status is a small shape plus a word (circle pass, diamond concern, square block, dash n/a), so colour is never the only cue.
- Nothing is collapsed and `@media print` shows every tab and every lens.
- Relative links are written relative to the output folder.

## Media rules
- **Diagrams: use the `diagram-design` skill** (`diagram-design:diagram-design` in Claude Code) for every flow, sequence or architecture diagram. Never hand-draw SVGs. Export a self-contained, sanitized SVG (viewBox, no scripts, no external references; same rule as `skills/solution-artifact/SKILL.md`), Anthropic warm palette (paper `#FAF9F5`), text at 11px or more, every arrow labelled. It must pass `validate` with no `svg-sanitized` warning.
- **Screenshots: prefer `.webp`** (lossy VP8 for UI, lossless VP8L for flat captures; VP8X also accepted). It keeps the embedded base64 HTML small. `.png` and `.jpg` are still accepted.

## Thai file
`<stem>.th.json`: `{key: {source_hash, text: {path: thai}}}`. Keys: `work`, `summary`, `repo.<name>`, `uc.<id>`, `lenses`, `deferred`, `skill_eval`. Ids, names, statuses, verdicts, viewports, paths and trace `detail` payloads are never translated. Use `i18n-diff` for the exact keys, hashes and English text.
