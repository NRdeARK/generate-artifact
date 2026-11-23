---
name: skill-eval-artifact
description: Render a dev-flow `skill-eval.json` (schema skill-eval/2) as ONE standalone HTML results page with an EN/TH toggle - gate verdict, per-arm table, per-case by variant matrix, runs with failed assertions inlined, errored runs, notes. Use when dev-flow's skill-eval stage has written skill-eval.json and the Owner needs a page to review it, or when the user asks to validate or render a skill-eval result. Not for intent/solution pages (solution-artifact) or sign-off pages.
---

# skill-eval-artifact

Turns the `skill-eval.json` that `dev-flow`'s `skill-eval.py` writes into a single readable page. The data contract is `dev-flow/docs/skill-eval-contract.md`; this skill never recomputes anything. The gate verdict is shown exactly as supplied.

## Commands

Run from the plugin root (`shared/` must sit next to `skills/`; symlink the skill or keep the plugin layout).

```sh
python skills/skill-eval-artifact/scripts/skill_eval_sync.py validate  <skill-eval.json> [--strict]
python skills/skill-eval-artifact/scripts/skill_eval_sync.py render    <skill-eval.json> [-o out.html] [--theme NAME|FILE.css] [--fonts local|google] [--dry-run]
python skills/skill-eval-artifact/scripts/skill_eval_sync.py i18n-diff <skill-eval.json>
```

- `validate`: exit 0 clean, 1 on errors (or warnings with `--strict`), 2 on unreadable data or missing `shared/`.
- `render`: refuses invalid data (exit 1). Default output is `<stem>.html` next to the input; fonts are copied to `fonts/` beside it.
- `i18n-diff`: prints the entries whose Thai in the sibling `<stem>.th.json` is missing or stale, as JSON.

## Steps

1. `validate` the file. Fix errors. A missing `.th.json` is a warning only.
2. If Thai is wanted, run `i18n-diff`, translate the listed entries into `<stem>.th.json` as `{key: {source_hash, text: {path: thai}}}`, run `i18n-diff` again until it prints `[]`.
3. `render`, then give the user the HTML path. Links to transcripts and grading files are relative, so keep the page next to the eval workspace or pass `-o` inside it.

## What the page shows (and rules)

- Top card: skill, mode, goal, reference with `reference_reason`, runner and grader models, time.
- Gate banner: `gate.verdict` as supplied, with `blocked_by` and `reasons`. Chips carry a marker and border style, not only color.
- Errored runs: always listed when any run has `status == "error"` or a non-null `error`, whatever the verdict.
- Arms in the order the file gives them (reference, then new); a case by variant matrix with reference and new side by side.
- Runs grouped by case and arm. Failed assertions (`passed == false`) are read from the adjacent `grading.json` and inlined in a collapsible block. A missing or unreadable grading file shows a notice instead.
- Paths in `transcript` and `grading` must stay inside the workspace. Anything else (`..`, absolute, drive letters, backslashes, URL schemes, escaping symlinks) is a validation error and is never read or linked.
- Only the fields listed in `skill-eval.md` are translatable. Grader evidence and run errors stay as written.
