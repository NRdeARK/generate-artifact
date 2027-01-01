# skill-eval page: data and Thai reference

Input: `skill-eval.json`, schema `skill-eval/2` (see `dev-flow/docs/skill-eval-contract.md`). Output: one standalone `.html`.

## Validation rules
| Code | Level | Rule |
|---|---|---|
| `schema` | error | `schema` is `skill-eval/2` |
| `missing-field`, `skill-mode`, `reference`, `models` | error | required strings; `mode` is `new` or `update`; `reference` is `none` or `old` |
| `reference-reason` | error | a reference that differs from the mode default (`new`: none, `update`: old) needs a `reference_reason` |
| `arm-order` | error | `arms[]` is exactly `[reference, "new"]` |
| `arm-field`, `variant-cell` | error | counts are integers; every case has `full`, `short`, `thai_typo` for each arm, each `pass`/`fail`/`error`/`missing` |
| `gate-verdict`, `gate-field` | error | verdict is `pass`/`block`/`inconclusive`; `blocked_by`, `reasons` are string lists |
| `gate-inconsistent` | warning | verdict `pass` while a new-arm variant is not `pass`. The page still shows the supplied verdict |
| `run-ref`, `run-status` | error | runs point at known case, arm and variant; `run` is 1/2/3 for full/short/thai_typo |
| `path-unsafe` | error | `transcript`/`grading` must resolve inside the workspace |
| `errored-count`, `regression-case`, `run-error`, `gate-blocked-by` | warning | counts disagree; update without a regression case; errored run with no message; unknown `blocked_by` value |
| `th-missing-file`, `th-missing`, `th-stale` | warning | Thai file absent, or entries missing or out of date |

## Notes guidance
Keep `notes[]` to what matters and is not already visible elsewhere on the page: insights, caveats, root-cause hypotheses, or follow-ups. Do not repeat the verdict, scores, pass/error counts, or token/time numbers. If there are no notes, leave `notes` empty (`[]`) and the Notes card is omitted.

## Thai file (`<stem>.th.json`)
`{key: {"source_hash": "<12 hex>", "text": {path: thai}}}`. Keys and paths:
`goal`/`goal`, `reference_reason`/`text`, `arm.<arm>`/`label` (custom arm labels only), `eval.<id>`/`behavior`, `eval.<id>.checks`/`<index>` (one entry per unique check text in a case, reused across every run of both arms), `gate`/`<reason index>` (unknown gate reasons only), `notes`/`<note index>`.
Standard `skill-eval.py` arm labels (`No skill`, `Old version (snapshot)`, `New version`), short matrix arm names (`old`, `none`, `new`), and standard gate reasons have built-in Thai; unknown gate reasons fall back to `<stem>.th.json`, then English.
Prompts, chat transcripts, tool calls, grader evidence, and run errors stay as recorded; the Thai view shows a short Thai note stating they are the original log.
Get the hash and the English text from `i18n-diff`. UI strings live in `shared/i18n/{en,th}.json` under the `se_` prefix.
