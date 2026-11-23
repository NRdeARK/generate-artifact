# signoff/1 reference

The Owner-facing summary is `dev-flow/docs/signoff-contract.md`. This file is the validator's own reference and must match `scripts/signoff_sync.py`. The script is the source of truth.

## Top level
`schema` (`signoff/1`), `generated_at`, `work`, `summary`, `use_cases[]`, `review_rounds[]`, `lenses`, `open_items[]`, `inconclusive_checks[]`, `out_of_scope[]`, optional `skill_eval`. All lists are required (they may be empty).

| Object | Fields |
|---|---|
| `work` | `slug`, `title`, `branch`, `verdict`, `repos[]` (at least one), optional `scope_links[]` `{label, path_or_url}` |
| `work.repos[]` | `name`, optional `branch`, `base_commit`, `commits[]` `{sha, message}` |
| `summary` | `goal`, `outcome`, optional `highlight` |
| `use_cases[]` | `id` (unique), `title`, `summary`, `commits[]` (shas), `tests[]` `{name, status, evidence}`, `review_verdict` |
| `review_rounds[]` | `round` (unique integer), `reviewer` `{name, vendor, mode?}`, `verdict`, optional `report_ref`, `review_ref`, `findings[]` `{id, severity, lens, summary, action, evidence, reason?}` |
| `lenses` | exactly `correctness`, `quality`, `fit`, `experience`, `responsibility`; each `{status, evidence, reason?}` |
| `inconclusive_checks[]` | `{check, reason}` |
| `skill_eval` | `skill_name`, `mode`, `reference`, `gate_verdict`, `arms[]` (strings or objects), `results_link`, optional `fallback_note` |

## Enums
- `verdict` (work, review, round): `ready`, `changes-needed`, `blocked`, `inconclusive`
- lens `status`: `pass`, `concern`, `n/a`, `inconclusive`
- test `status`: `pass`, `fail`, `inconclusive`
- finding `severity`: `blocker`, `major`, `minor`, `nit`; `lens`: one of the five
- `skill_eval.mode`: `new`, `update`; `gate_verdict`: `pass`, `block`, `inconclusive`

A finding is **open** unless its `action` is `fixed`, `resolved` or `no-change`.

## Findings by code
| Code | Severity | Meaning |
|---|---|---|
| `bad-schema`, `missing-field`, `bad-shape`, `bad-status` | error | wrong id, absent field, wrong type, value outside the enum |
| `missing-lens`, `duplicate-lens`, `unknown-lens` | error | the five lenses must each appear exactly once |
| `na-no-reason` | error | `n/a` outside `experience` needs a non-blank `reason` |
| `duplicate-id` | error | repeated use-case id or round number |
| `bad-link` | error | not an https URL and not a workspace-confined relative path (`..`, absolute, drive letter, backslash, scheme such as `javascript:`, credentials, port). Never rendered as a link |
| `ready-with-open-blocker`, `ready-with-inconclusive` | warning | `work.verdict` is `ready` while a blocker finding is open or a lens is inconclusive |
| `unknown-commit` | warning | a use-case commit is not listed under any repo |
| `fallback-note-missing` | warning | `skill_eval.results_link` is a workspace file but `fallback_note` is blank |
| `th-missing`, `th-stale` | warning | Thai absent or out of date in `<stem>.th.json` |
| `link-missing` | info | a relative link target does not exist yet (shown, never counted) |

## Rendering
- Status chips use the shared `.st-pass|block|inconclusive|concern` classes: text label plus marker plus border style, so colour is never the only cue.
- Inconclusive checks, inconclusive tests and inconclusive lenses appear in one amber dashed section. Test counts never include them as passed.
- Relative links are written relative to the output folder.
- Nothing is collapsed, so a printout shows everything (`@media print` keeps cards together).

## Thai file
`<stem>.th.json`: `{key: {source_hash, text: {path: thai}}}`. Keys: `work`, `summary`, `uc.<id>`, `round.<n>`, `lenses`, `open_items`, `out_of_scope`, `inconclusive_checks`, `skill_eval`. Ids, shas, names, statuses, verdicts, paths and commit messages are never translated. Use `i18n-diff` for the exact keys, hashes and English text.
